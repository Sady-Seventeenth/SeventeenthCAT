import base64
import json
import logging
import re
import threading
import requests
from typing import List, Optional
from .app_logging import token_fingerprint
from .deduplicator import UnifiedTrack, parse_sc_title
from .config import CONFIG_DIR, load_config, update_config

logger = logging.getLogger(__name__)


def normalize_token(token) -> str:
    """Strip copy/paste decoration without altering the token itself."""
    token = (token or "").strip().strip("\"'").strip()
    if token.lower().startswith("oauth "):
        token = token[6:].strip()
    return token.strip()


class SoundCloudError(Exception):
    """Base error for SoundCloud account operations."""


class SoundCloudAuthError(SoundCloudError):
    """The stored token is missing, expired or rejected."""


class SoundCloudAPIError(SoundCloudError):
    """The API answered with an unexpected status."""


def soundcloud_thumbnail(info):
    """yt-dlp flat search uses `thumbnails`, not necessarily `thumbnail`."""
    candidates = []
    direct = info.get("thumbnail")
    if isinstance(direct, str) and direct:
        candidates.append({"url": direct})
    candidates.extend(thumb for thumb in info.get("thumbnails", []) or [] if isinstance(thumb, dict) and thumb.get("url"))
    if not candidates:
        return ""
    def score(pair):
        index, thumb = pair
        width, height = thumb.get("width") or 0, thumb.get("height") or 0
        return width * height, width, thumb.get("preference") or 0, index
    return max(enumerate(candidates), key=score)[1]["url"]


class FallbackBackend:
    """
    Handles secondary search and stream resolution for SoundCloud and alternative sources.
    """
    def __init__(self, proxy: str = ""):
        self.proxy = proxy.strip()
        self.soundcloud_token = load_config().get("soundcloud_token", "").strip()
        self.soundcloud_datadome = load_config().get("soundcloud_datadome", "").strip()
        self.sc_username = ""
        self.sc_user_id: Optional[int] = None
        self._closed = False
        self._token_rejected = False
        self.blocked_by_datadome = False
        self.last_error = ""
        self.last_status: Optional[int] = None
        self.sc_client_id: Optional[str] = None
        # Public client IDs. Only the first one was confirmed to answer 200;
        # candidates are validated before they are adopted (see
        # ``_refresh_client_id``), so a dead id never replaces a working one.
        self._known_client_ids = [
            "qLcgHhXgeEFFaSolTB9I71LBsqncsD93",
            "N43fO9gS13UeZ0qR8c8T3V8s7B0fW9c3",
            "iZIs9mchVcX5lhVR1EzGCcyUbdTGsvqu",
            "a3e059563d7fd3372b49b37f00a00bcf"
        ]
        self._current_cid_idx = 0
        self._client_id_lock = threading.Lock()
        self._init_cached_client_id()

    def set_proxy(self, proxy: str):
        self.proxy = proxy.strip()

    def set_token(self, token: str) -> None:
        token = normalize_token(token)
        if token != self.soundcloud_token:
            # A different account must not reuse the previous profile id.
            self.sc_username = ""
            self.sc_user_id = None
            logger.info("SoundCloud: установлен новый токен (sha256 %s)",
                        token_fingerprint(token))
        self.soundcloud_token = token
        self._token_rejected = False
        self.blocked_by_datadome = False
        self.last_error = ""
        self.last_status = None
        if not self.soundcloud_token:
            self.sc_username = ""
            self.sc_user_id = None

    def set_datadome(self, value: str) -> None:
        """Remember the DataDome session cookie captured in the browser."""
        value = (value or "").strip()
        if value.lower().startswith("datadome="):
            value = value.split("=", 1)[1]
        value = value.split(";", 1)[0].strip()
        if value != self.soundcloud_datadome:
            self.soundcloud_datadome = value
            logger.info("SoundCloud: DataDome-cookie обновлён (длина %d)", len(value))

    @property
    def is_authorized(self) -> bool:
        return bool(self.soundcloud_token) and not self._token_rejected

    def account_login(self) -> str:
        return self.sc_username if self.is_authorized else ""

    def _get_headers(self, include_datadome: bool = True) -> dict:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        }
        if self.soundcloud_token:
            headers["Authorization"] = f"OAuth {self.soundcloud_token}"
        if include_datadome and self.soundcloud_datadome:
            # The browser session owns this cookie; DataDome checks it on every
            # write.  ``X-Datadome-Clientid`` mirrors what the site's JS sends.
            headers["Cookie"] = f"datadome={self.soundcloud_datadome}"
            headers["X-Datadome-Clientid"] = self.soundcloud_datadome
        return headers

    @staticmethod
    def _get_public_headers() -> dict:
        return {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        }

    def _public_api_get(self, url: str, params_builder=None, timeout: int = 6):
        """GET a public SoundCloud api-v2 endpoint with automatic anonymous fallback on 401/403."""
        for attempt in range(2):
            if self._closed:
                return None
            cid = self._get_active_client_id()
            params = params_builder(cid) if params_builder else None
            target_url = url if params is not None else (
                f"{url}{'&' if '?' in url else '?'}client_id={cid}" if "client_id=" not in url else url
            )
            headers = self._get_headers(include_datadome=False) if self.is_authorized else self._get_public_headers()
            r = requests.get(
                target_url, params=params, headers=headers,
                proxies=self._get_proxies_dict(), timeout=timeout,
            )
            if r.status_code in (401, 403) and "Authorization" in headers:
                orig_status = r.status_code
                r_pub = requests.get(
                    target_url, params=params, headers=self._get_public_headers(),
                    proxies=self._get_proxies_dict(), timeout=timeout,
                )
                if r_pub.status_code == 200:
                    if orig_status == 401:
                        self._mark_token_rejected()
                    return r_pub
                r = r_pub
            if r.status_code == 200:
                return r
            if r.status_code in (401, 403) and attempt == 0:
                self._refresh_client_id(failed_cid=cid)
                continue
            return r
        return None

    @staticmethod
    def _profile_from_payload(data: dict) -> dict:
        username = data.get("username") or "SoundCloud User"
        plan_info = data.get("plan")
        plan_name = plan_info.get("vendor") if isinstance(plan_info, dict) else (plan_info or "Free")
        return {
            "id": data.get("id"),
            "username": username,
            "avatar_url": data.get("avatar_url") or "",
            "permalink": data.get("permalink_url") or data.get("permalink") or "",
            "plan": plan_name,
            "raw": data,
        }

    def _fetch_profile(self, token: str, timeout: int = 6):
        """Return ``(profile, status, reason)`` without mutating backend state.

        ``api-v2`` first (needs a public client id), then the official API with
        the OAuth header only. A 401 from both means the token is dead; a 403
        from api-v2 can simply mean a stale client id, so the official API is
        always tried before declaring the token invalid.
        """
        token = normalize_token(token)
        if not token:
            return None, None, "Токен пустой."
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Authorization": f"OAuth {token}",
        }
        attempts = []
        try:
            response = requests.get(
                "https://api-v2.soundcloud.com/me",
                params={"client_id": self._get_active_client_id()},
                headers=headers,
                proxies=self._get_proxies_dict(),
                timeout=timeout,
            )
            if response.status_code == 200:
                return self._profile_from_payload(response.json()), 200, ""
            attempts.append(("api-v2", response.status_code))
            logger.info("SoundCloud /me (api-v2) ответил HTTP %s", response.status_code)
        except requests.RequestException as exc:
            attempts.append(("api-v2", type(exc).__name__))
            logger.warning("SoundCloud /me (api-v2) недоступен: %s", type(exc).__name__)

        try:
            response = requests.get(
                "https://api.soundcloud.com/me",
                headers=headers,
                proxies=self._get_proxies_dict(),
                timeout=timeout,
            )
            if response.status_code == 200:
                return self._profile_from_payload(response.json()), 200, ""
            attempts.append(("api", response.status_code))
            logger.info("SoundCloud /me (official) ответил HTTP %s", response.status_code)
        except requests.RequestException as exc:
            attempts.append(("official", type(exc).__name__))
            logger.warning("SoundCloud /me (official) недоступен: %s", type(exc).__name__)

        statuses = [value for _, value in attempts if isinstance(value, int)]
        if 401 in statuses or 403 in statuses:
            status = 401 if 401 in statuses else 403
            return None, status, (
                f"SoundCloud отклонил токен (HTTP {status}). "
                "Войди на soundcloud.com заново и повтори перенос."
            )
        if 429 in statuses:
            return None, 429, "SoundCloud ограничил частоту запросов (HTTP 429). Подожди минуту."
        if any(isinstance(value, int) and value >= 500 for value in statuses):
            return None, 500, "Сервер SoundCloud временно недоступен (HTTP 5xx)."
        if statuses:
            return None, statuses[0], f"SoundCloud ответил HTTP {statuses[0]}."
        names = ", ".join(str(value) for _, value in attempts) or "сеть"
        return None, None, (
            f"Нет связи с SoundCloud ({names}). Проверь интернет и прокси в настройках."
        )

    def verify_token(self, token: str) -> dict:
        """Validate a pasted/browser token without touching the current session."""
        token = normalize_token(token)
        if not token:
            return {"ok": False, "profile": None, "status": None,
                    "reason": "Токен пустой."}
        profile, status, reason = self._fetch_profile(token)
        if profile:
            logger.info("SoundCloud: токен подтверждён (sha256 %s)", token_fingerprint(token))
            return {"ok": True, "profile": profile, "status": 200, "reason": ""}
        logger.warning("SoundCloud: токен не подтверждён (sha256 %s, HTTP %s): %s",
                       token_fingerprint(token), status, reason)
        return {"ok": False, "profile": None, "status": status, "reason": reason}

    def get_user_profile(self) -> Optional[dict]:
        if not self.soundcloud_token:
            return None
        profile, status, reason = self._fetch_profile(self.soundcloud_token)
        self.last_status = status
        if profile:
            self.sc_username = profile["username"]
            self.sc_user_id = profile["id"]
            self._token_rejected = False
            self.last_error = ""
            return profile
        self.last_error = reason
        if status == 401:
            self._mark_token_rejected()
        logger.warning("SoundCloud get_user_profile failed (HTTP %s): %s", status, reason)
        return None

    def get_user_likes(self, limit: Optional[int] = None) -> List[UnifiedTrack]:
        if not self.soundcloud_token:
            return []
        if not self.sc_user_id:
            self.get_user_profile()

        user_id = self.sc_user_id
        if user_id:
            base_url = f"https://api-v2.soundcloud.com/users/{user_id}/track_likes"
        else:
            base_url = "https://api-v2.soundcloud.com/me/track_likes"

        tracks = []
        seen_tids = set()
        page_size = min(limit, 50) if limit else 50
        last_status = None
        last_error = ""

        for attempt in range(2):
            if self._closed:
                return []
            cid = self._get_active_client_id()
            headers = self._get_headers()
            url = base_url
            # Without linked_partitioning the collection usually ends after the
            # first page, so a large library would be marked "fully synced"
            # while only the first 50 likes were imported.
            params = {"client_id": cid, "limit": page_size,
                      "linked_partitioning": "true"}

            try:
                retry_with_fresh_id = False
                while url:
                    cur_params = params if "client_id" not in url else None
                    r = requests.get(url, params=cur_params, headers=headers,
                                     proxies=self._get_proxies_dict(), timeout=7)
                    last_status = r.status_code
                    if r.status_code == 404 and "me/track_likes" in url:
                        if not self.sc_user_id:
                            self.get_user_profile()
                        if self.sc_user_id:
                            url = f"https://api-v2.soundcloud.com/users/{self.sc_user_id}/track_likes"
                            continue
                    if r.status_code in (401, 403):
                        if attempt == 0:
                            self._refresh_client_id(failed_cid=cid)
                            retry_with_fresh_id = True
                            break  # retry once with the refreshed client id
                        if r.status_code == 401:
                            self._mark_token_rejected()
                            raise SoundCloudAuthError(
                                "SoundCloud отклонил токен (HTTP 401)")
                        raise SoundCloudAPIError(
                            "SoundCloud ограничил доступ (HTTP 403)")
                    if r.status_code != 200:
                        raise SoundCloudAPIError(
                            f"SoundCloud ответил HTTP {r.status_code}")

                    data = r.json()
                    collection = data.get("collection", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
                    for entry in collection:
                        track_data = entry.get("track") if (isinstance(entry, dict) and "track" in entry) else entry
                        t = self._parse_sc_track(track_data)
                        if t and t.track_id not in seen_tids:
                            seen_tids.add(t.track_id)
                            tracks.append(t)
                            if limit and len(tracks) >= limit:
                                return tracks

                    next_href = data.get("next_href") if isinstance(data, dict) else None
                    if next_href and (not limit or len(tracks) < limit):
                        if "client_id=" not in next_href:
                            sep = "&" if "?" in next_href else "?"
                            next_href = f"{next_href}{sep}client_id={cid}"
                        url = next_href
                    else:
                        url = None

                if retry_with_fresh_id:
                    continue
                return tracks
            except SoundCloudError:
                raise
            except Exception as e:
                last_error = f"{type(e).__name__}: {e}"
                logger.warning("SoundCloud get_user_likes attempt %d failed: %s",
                               attempt + 1, last_error, exc_info=True)
                self._refresh_client_id(failed_cid=cid)

        if last_status == 401:
            self._mark_token_rejected()
            raise SoundCloudAuthError("SoundCloud отклонил токен")
        raise SoundCloudAPIError(
            last_error or f"SoundCloud недоступен (HTTP {last_status})")

    @staticmethod
    def _token_claims(token: str) -> dict:
        """Decode the OAuth JWT payload without verifying the signature."""
        parts = (token or "").split(".")
        if len(parts) != 3:
            return {}
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        try:
            data = json.loads(base64.urlsafe_b64decode(payload))
        except (ValueError, TypeError, UnicodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _token_user_id(self) -> Optional[int]:
        sub = str(self._token_claims(self.soundcloud_token).get("sub") or "")
        match = re.search(r"users:(\d+)$", sub)
        return int(match.group(1)) if match else None

    def _token_client_id(self) -> str:
        value = self._token_claims(self.soundcloud_token).get("client_id")
        return value.strip() if isinstance(value, str) else ""

    def _resolve_user_id(self) -> Optional[int]:
        if self.sc_user_id:
            return int(self.sc_user_id)
        user_id = self._token_user_id()
        if user_id:
            self.sc_user_id = user_id
            logger.info("SoundCloud: id аккаунта %s взят из токена", user_id)
            return user_id
        profile = self.get_user_profile()
        if profile and profile.get("id"):
            return int(profile["id"])
        return None

    def _mark_token_rejected(self) -> None:
        if not self._token_rejected:
            logger.warning("SoundCloud отклонил токен; требуется повторный вход")
        self._token_rejected = True

    def shutdown(self):
        self._closed = True

    def _get_proxies_dict(self) -> Optional[dict]:
        if self.proxy:
            return {"http": self.proxy, "https": self.proxy}
        return None

    def _init_cached_client_id(self):
        try:
            saved_cid = (load_config().get("soundcloud_client_id") or "").strip()
            if saved_cid and len(saved_cid) == 32:
                self.sc_client_id = saved_cid
                return
        except Exception:
            pass
        try:
            import yt_dlp
            ydl_opts = {'quiet': True, 'cachedir': str(CONFIG_DIR / 'ytdlp')}
            if self.proxy:
                ydl_opts['proxy'] = self.proxy
            ydl = yt_dlp.YoutubeDL(ydl_opts)
            cached = ydl.cache.load('soundcloud', 'client_id')
            if cached and isinstance(cached, str) and len(cached) == 32:
                self.sc_client_id = cached
        except Exception:
            pass

    def _save_client_id(self, client_id: str) -> None:
        self.sc_client_id = client_id
        try:
            update_config(soundcloud_client_id=client_id)
        except Exception:
            logger.debug("SoundCloud: не удалось сохранить client_id", exc_info=True)

    def warmup_client_id(self) -> Optional[str]:
        """Validate or refresh SoundCloud client_id ahead of user interaction."""
        if self._closed:
            return None
        cid = self._get_active_client_id()
        if self._validate_client_id(cid):
            self._save_client_id(cid)
            return cid
        return self._refresh_client_id(failed_cid=cid)

    def get_active_client_id(self) -> str:
        return self._get_active_client_id()

    def _get_active_client_id(self) -> str:
        if self.sc_client_id:
            return self.sc_client_id
        return self._known_client_ids[self._current_cid_idx % len(self._known_client_ids)]

    def _validate_client_id(self, client_id: str) -> bool:
        """A cheap request that proves the id still works before adopting it."""
        if not client_id or len(client_id) != 32:
            return False
        try:
            response = requests.get(
                "https://api-v2.soundcloud.com/search/tracks",
                params={"q": "test", "client_id": client_id, "limit": 1},
                headers={"User-Agent": "Mozilla/5.0"},
                proxies=self._get_proxies_dict(),
                timeout=6,
            )
            valid = response.status_code == 200
        except requests.RequestException as exc:
            logger.debug("SoundCloud client_id validation failed: %s", type(exc).__name__)
            return False
        logger.info("SoundCloud client_id %s… %s",
                    client_id[:6], "рабочий" if valid else "отклонён")
        return valid

    def _refresh_client_id(self, failed_cid: Optional[str] = None):
        """Find a *working* client_id; never rotate into a known-dead one."""
        with self._client_id_lock:
            if self.sc_client_id and failed_cid and self.sc_client_id != failed_cid:
                return self.sc_client_id

            # 1. yt-dlp cache is a good candidate, but it can be stale.
            try:
                import yt_dlp
                ydl_opts = {'quiet': True, 'cachedir': str(CONFIG_DIR / 'ytdlp')}
                if self.proxy:
                    ydl_opts['proxy'] = self.proxy
                ydl = yt_dlp.YoutubeDL(ydl_opts)
                cached = ydl.cache.load('soundcloud', 'client_id')
                if cached and cached != self.sc_client_id and cached != failed_cid and self._validate_client_id(cached):
                    self._save_client_id(cached)
                    return cached
            except Exception:
                logger.debug("SoundCloud: yt-dlp client_id cache read failed", exc_info=True)

            # 2. Scrape soundcloud.com. The page is often behind a challenge or
            # times out, so this stays best-effort and every hit is validated.
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            }
            try:
                response = requests.get(
                    "https://soundcloud.com", headers=headers,
                    proxies=self._get_proxies_dict(), timeout=6,
                )
                if response.status_code == 200:
                    scripts = re.findall(
                        r'src="(https://a-v2\.sndcdn\.com/assets/[^"]+\.js)"', response.text
                    )
                    for script in reversed(scripts[-6:]):
                        try:
                            js = requests.get(
                                script, headers=headers,
                                proxies=self._get_proxies_dict(), timeout=4,
                            ).text
                        except requests.RequestException:
                            continue
                        for match in re.findall(r'client_id[:=]"?([a-zA-Z0-9]{32})"?', js):
                            if match != self.sc_client_id and match != failed_cid and self._validate_client_id(match):
                                self._save_client_id(match)
                                return match
            except requests.RequestException as exc:
                logger.warning("SoundCloud: не удалось прочитать soundcloud.com (%s)",
                               type(exc).__name__)

            # 3. Known ids: validate in order instead of blindly rotating.
            for candidate in self._known_client_ids:
                if candidate == self.sc_client_id or candidate == failed_cid:
                    continue
                if self._validate_client_id(candidate):
                    self._save_client_id(candidate)
                    return candidate

            logger.warning("SoundCloud: рабочих client_id не найдено; оставляем %s…",
                           (self.sc_client_id or self._known_client_ids[0])[:6])
            return self.sc_client_id or self._known_client_ids[0]

    def search_tracks(self, query: str, limit: int = 15, allow_ytdlp: bool = True) -> List[UnifiedTrack]:
        if not query.strip():
            return []

        # 1. Try SoundCloud API search
        results = self._search_soundcloud_api(query, limit)
        if results or not allow_ytdlp:
            return results

        # 2. Try yt-dlp SoundCloud search if direct API was throttled or blocked
        return self._search_ytdlp_soundcloud(query, limit)

    def _parse_sc_track(self, item: dict) -> Optional[UnifiedTrack]:
        if not isinstance(item, dict) or not item.get("id"):
            return None

        # Exclude blocked tracks or short snippet previews (SoundCloud Go+)
        if item.get("policy") in ("BLOCK", "SNIP", "MONETIZATION_BLOCKED"):
            return None

        title = item.get("title") or "Untitled"
        user = item.get("user") or {}
        uploader = user.get("username") or "Unknown"
        duration_sec = int((item.get("duration") or 0) / 1000)
        cover_url = item.get("artwork_url") or user.get("avatar_url") or ""
        track_id = str(item.get("id"))

        # Filter transcodings: strictly reject DRM-encrypted formats ('cbc-encrypted-hls', 'ctr-encrypted-hls')
        # and reject tracks where transcodings are marked as snipped (SoundCloud Go+ preview snippets)
        stream_target = self._pick_transcoding_url(item)

        # 3. If no direct API transcodings, fallback to permalink_url for yt-dlp resolver
        if not stream_target and item.get("permalink_url"):
            stream_target = item.get("permalink_url")

        # If no stream target could be found, reject track
        if not stream_target:
            return None

        parsed_artist, parsed_title = parse_sc_title(title, uploader)
        return UnifiedTrack(
            track_id=track_id,
            title=parsed_title,
            artist=parsed_artist,
            duration_sec=duration_sec,
            source="soundcloud",
            cover_url=cover_url,
            stream_url=stream_target,
            extra={
                "sc_raw": item,
                "uploader": uploader,
                "raw_title": title,
                "playback_count": int(item.get("playback_count") or 0),
                "likes_count": int(item.get("likes_count") or item.get("favoritings_count") or 0),
                "verified": bool(user.get("verified", False)),
                "has_artwork": bool(item.get("artwork_url")),
                "permalink_url": item.get("permalink_url") or "",
            },
        )

    def get_related_tracks(self, track_id: str, limit: int = 15) -> List[UnifiedTrack]:
        if not track_id:
            return []
        url = f"https://api-v2.soundcloud.com/tracks/{track_id}/related"
        try:
            r = self._public_api_get(url, lambda cid: {"client_id": cid, "limit": limit}, timeout=6)
            if r is not None and r.status_code == 200:
                data = r.json()
                tracks = []
                for item in data.get("collection", []):
                    t = self._parse_sc_track(item)
                    if t:
                        tracks.append(t)
                return tracks
        except Exception:
            pass
        return []

    def find_alternative_reupload(self, artist: str, title: str, original_duration: int = 0, exclude_track_id: str = "") -> Optional[UnifiedTrack]:
        """
        Searches for a working full unblocked re-upload on SoundCloud for a track that failed
        due to SoundCloud Go+ restriction (policy: SNIP/BLOCK), geo-block, or 403 stream error.
        """
        from .deduplicator import normalize_song_title, clean_string, fuzzy_ratio, parse_sc_title
        import urllib.parse
        
        cid = self._get_active_client_id()
        if artist:
            queries = [
                f"{artist} {title}".strip(),
                f"{artist} - {title}".strip(),
            ]
        else:
            queries = [f"{title}".strip()]
        
        clean_orig_artist = clean_string(artist)
        clean_orig_title = normalize_song_title(title)
        
        candidates = []
        seen_tids = {str(exclude_track_id)} if exclude_track_id else set()
        
        for q in queries:
            if not q:
                continue
            try:
                url = f"https://api-v2.soundcloud.com/search/tracks?q={urllib.parse.quote(q)}&limit=20"
                r = self._public_api_get(url, timeout=5)
                if r is not None and r.status_code == 200:
                    data = r.json()
                    for item in data.get("collection", []):
                        tid = str(item.get("id"))
                        if tid in seen_tids:
                            continue
                        seen_tids.add(tid)
                        
                        # Strictly reject Go+ snippet/blocked tracks
                        if item.get("policy") in ("BLOCK", "SNIP", "MONETIZATION_BLOCKED"):
                            continue
                            
                        # Verify unblocked transcodings
                        media = item.get("media", {}).get("transcodings", [])
                        if not any(not m.get("snipped") and m.get("format", {}).get("protocol") in ("progressive", "hls") for m in media):
                            continue
                            
                        parsed = self._parse_sc_track(item)
                        if not parsed:
                            continue
                            
                        # Strictly reject snippets / teasers
                        if original_duration > 60 and parsed.duration_sec < 45:
                            continue

                        p_artist, p_title = (parsed.artist, parsed.title) if (parsed.extra or {}).get("raw_title") else parse_sc_title(parsed.title, parsed.artist)
                        c_artist = clean_string(p_artist)
                        c_title = normalize_song_title(p_title)
                        raw_c_artist = clean_string(parsed.artist)
                        raw_c_title = normalize_song_title(parsed.title)

                        a_sim = max(fuzzy_ratio(clean_orig_artist, c_artist), fuzzy_ratio(clean_orig_artist, raw_c_artist))
                        artist_matched = (a_sim >= 65) or (clean_orig_artist and clean_orig_artist in c_artist) or (clean_orig_artist and clean_orig_artist in parsed.title.lower())
                        if clean_orig_artist and not artist_matched:
                            continue

                        t_sim = max(fuzzy_ratio(clean_orig_title, c_title), fuzzy_ratio(clean_orig_title, raw_c_title))
                        title_matched = (t_sim >= 70) or (clean_orig_title in c_title) or (clean_orig_title in raw_c_title)
                        if not title_matched:
                            continue

                        if original_duration > 0 and parsed.duration_sec > 0:
                            diff = abs(parsed.duration_sec - original_duration)
                            if diff > 60:
                                continue

                        from .deduplicator import extract_track_variants, UNWANTED_COMMUNITY_VARIANTS
                        orig_variants = extract_track_variants(title)
                        cand_variants = extract_track_variants(parsed.title)
                        if (cand_variants - orig_variants) & UNWANTED_COMMUNITY_VARIANTS:
                            continue

                        score = t_sim * 0.6 + a_sim * 0.4
                        if score < 65.0:
                            continue
                        if cand_variants != orig_variants:
                            score -= 20
                        if original_duration > 0 and parsed.duration_sec > 0:
                            diff = abs(parsed.duration_sec - original_duration)
                            if diff <= 15:
                                score += 15
                            elif diff > 50:
                                score -= 25
                        if score >= 65.0:
                            candidates.append((score, parsed))
            except Exception:
                pass
                
            if candidates:
                break

        if not candidates:
            # Fallback to yt-dlp search if SoundCloud API was blocked/rate-limited
            for q in queries:
                if not q:
                    continue
                ytdlp_tracks = self._search_ytdlp_soundcloud(q, limit=10)
                for parsed in ytdlp_tracks:
                    if not parsed or parsed.track_id in seen_tids:
                        continue
                    seen_tids.add(parsed.track_id)
                    if original_duration > 60 and parsed.duration_sec < 45:
                        continue
                    p_artist, p_title = parse_sc_title(parsed.title, parsed.artist)
                    c_artist = clean_string(p_artist)
                    c_title = normalize_song_title(p_title)
                    raw_c_artist = clean_string(parsed.artist)
                    raw_c_title = normalize_song_title(parsed.title)

                    a_sim = max(fuzzy_ratio(clean_orig_artist, c_artist), fuzzy_ratio(clean_orig_artist, raw_c_artist))
                    artist_matched = (a_sim >= 65) or (clean_orig_artist and clean_orig_artist in c_artist) or (clean_orig_artist and clean_orig_artist in parsed.title.lower())
                    if clean_orig_artist and not artist_matched:
                        continue

                    t_sim = max(fuzzy_ratio(clean_orig_title, c_title), fuzzy_ratio(clean_orig_title, raw_c_title))
                    title_matched = (t_sim >= 70) or (clean_orig_title in c_title) or (clean_orig_title in raw_c_title)
                    if not title_matched:
                        continue

                    if original_duration > 0 and parsed.duration_sec > 0:
                        diff = abs(parsed.duration_sec - original_duration)
                        if diff > 60:
                            continue

                    score = t_sim * 0.6 + a_sim * 0.4
                    if score < 65.0:
                        continue
                    t_l = parsed.title.lower()
                    if any(w in t_l for w in ["remix", "slowed", "reverb", "nightcore", "sped up"]):
                        score -= 20
                    if original_duration > 0 and parsed.duration_sec > 0:
                        diff = abs(parsed.duration_sec - original_duration)
                        if diff <= 15:
                            score += 15
                        elif diff > 50:
                            score -= 25
                    if score >= 65.0:
                        candidates.append((score, parsed))
                if candidates:
                    break
                
        candidates.sort(key=lambda x: x[0], reverse=True)
        for score, cand in candidates:
            if score < 65.0:
                continue
            stream = self.resolve_stream_url(cand)
            if stream:
                return cand
                
        return None

    def search_uncensored_alternative(self, artist: str, title: str, allow_ytdlp: bool = True) -> Optional[UnifiedTrack]:
        clean_title = re.sub(r'(?i)\s*[\(\[\{]?(?:clean(?:\s+version)?|censored|радиоверсия|радио(?:\s+версия)?|radio(?:\s+edit)?)[\)\]\}]?', '', title).strip()
        query = f"{artist} {clean_title}".strip()
        if not query:
            return None
        candidates = self.search_tracks(query, limit=5, allow_ytdlp=allow_ytdlp)
        if not candidates:
            return None
        from .deduplicator import fuzzy_ratio
        clean_title_l = clean_title.lower()
        from .deduplicator import clean_string
        clean_artist_l = clean_string(artist)
        best_candidate = None
        best_score = 0.0
        for cand in candidates:
            cand_title_l = cand.title.lower()
            if any(w in cand_title_l for w in ['clean', 'censored', 'радиоверсия']):
                continue
            cand_artist_l = clean_string(cand.artist)
            a_sim = fuzzy_ratio(clean_artist_l, cand_artist_l)
            artist_in_title = clean_artist_l in cand_title_l
            if a_sim < 65 and not artist_in_title:
                continue
            t_sim = fuzzy_ratio(clean_title_l, cand_title_l)
            if t_sim < 70 and clean_title_l not in cand_title_l:
                continue
            score = t_sim * 0.6 + a_sim * 0.4
            if score > best_score and score >= 68.0:
                best_score = score
                best_candidate = cand
        return best_candidate

    def _search_soundcloud_api(self, query: str, limit: int) -> List[UnifiedTrack]:
        url = "https://api-v2.soundcloud.com/search/tracks"
        api_limit = min(50, max(limit * 2, 30))

        def _run_query(q: str) -> List[UnifiedTrack]:
            try:
                r = self._public_api_get(url, lambda cid: {"q": q, "client_id": cid, "limit": api_limit}, timeout=5)
                if r is not None and r.status_code == 200:
                    data = r.json()
                    tracks = []
                    for item in data.get("collection", []):
                        t = self._parse_sc_track(item)
                        if t:
                            tracks.append(t)
                    return tracks
            except Exception:
                pass
            return []

        results = _run_query(query)
        if not results:
            from .deduplicator import fix_keyboard_layout
            alt = fix_keyboard_layout(query)
            if alt:
                results = _run_query(alt)
        return results[:api_limit]

    def _search_ytdlp_soundcloud(self, query: str, limit: int) -> List[UnifiedTrack]:
        try:
            import yt_dlp
            ydl_opts = {
                'quiet': True,
                'extract_flat': True,
                'skip_download': True,
                'noplaylist': True,
                'socket_timeout': 5,
                'retries': 1,
                'extractor_retries': 1,
                'cachedir': str(CONFIG_DIR / 'ytdlp'),
            }
            if self.proxy:
                ydl_opts['proxy'] = self.proxy

            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                search_query = f"scsearch{limit}:{query}"
                info = ydl.extract_info(search_query, download=False)
                tracks = []
                for entry in info.get("entries", []) if info else []:
                    if not entry:
                        continue
                    raw_title = entry.get("title") or "Untitled"
                    raw_uploader = entry.get("uploader") or "Unknown"
                    parsed_artist, parsed_title = parse_sc_title(raw_title, raw_uploader)
                    t = UnifiedTrack(
                        track_id=str(entry.get("id")),
                        title=parsed_title,
                        artist=parsed_artist,
                        duration_sec=int(entry.get("duration") or 0),
                        source="soundcloud",
                        cover_url=soundcloud_thumbnail(entry),
                        stream_url=entry.get("url") or "",
                        extra={"ytdlp_entry": entry, "uploader": raw_uploader, "raw_title": raw_title}
                    )
                    tracks.append(t)
                return tracks
        except Exception:
            return []

    @staticmethod
    def _pick_transcoding_url(item: dict) -> Optional[str]:
        """Return the best unencrypted progressive or HLS transcoding URL from a track payload."""
        media = (item.get("media") or {}).get("transcodings") or []
        valid_transcodings = [m for m in media if isinstance(m, dict) and not m.get("snipped")]
        for proto in ("progressive", "hls"):
            for m in valid_transcodings:
                if (m.get("format") or {}).get("protocol") == proto and m.get("url"):
                    return m.get("url")
        return None

    def resolve_stream_url(self, track: UnifiedTrack) -> Optional[str]:
        """
        Resolves direct playable audio stream URL from SoundCloud transcoding endpoint.
        """
        if not track.stream_url:
            return None
        
        # If it's already a direct mp3 link
        if track.stream_url.startswith("http") and any(ext in track.stream_url.split('?')[0] for ext in (".mp3", ".m3u8", ".aac", ".ogg")):
            return track.stream_url

        # Flat yt-dlp search results may contain a SoundCloud page, not an API
        # transcoding endpoint. Resolve it rather than treating HTML as JSON.
        from urllib.parse import urlparse
        if urlparse(track.stream_url).hostname in ("soundcloud.com", "www.soundcloud.com", "m.soundcloud.com"):
            try:
                import yt_dlp
                options = {
                    'quiet': True, 'no_warnings': True, 'noplaylist': True,
                    'format': 'bestaudio/best', 'socket_timeout': 5,
                    'retries': 1, 'extractor_retries': 1, 'cachedir': str(CONFIG_DIR / 'ytdlp'),
                }
                if self.proxy:
                    options['proxy'] = self.proxy
                with yt_dlp.YoutubeDL(options) as ydl:
                    info = ydl.extract_info(track.stream_url, download=False)
                    return info.get('url') if info else None
            except Exception as error:
                print(f"SoundCloud page resolution failed: {type(error).__name__}")
                return None

        try:
            r = self._public_api_get(track.stream_url, timeout=5)
            if r is not None and r.status_code == 200:
                data = r.json()
                if isinstance(data, dict):
                    if data.get("url"):
                        return data.get("url")
                    transcoding_url = self._pick_transcoding_url(data)
                    if transcoding_url:
                        r2 = self._public_api_get(transcoding_url, timeout=5)
                        if r2 is not None and r2.status_code == 200:
                            return r2.json().get("url")
        except Exception as e:
            print(f"SoundCloud stream resolution failed: {type(e).__name__}")
        return None


# --- Short SoundCloud preview replacement -------------------------------------

PREVIEW_FULL_MIN_SEC = 30


def pick_full_version(candidates, artist: str, title: str,
                      min_duration_sec: int = PREVIEW_FULL_MIN_SEC,
                      exclude_track_id: str = "") -> Optional[UnifiedTrack]:
    """Pick the best candidate that is longer than a short preview.

    Shared by the SoundCloud and Yandex phases of preview replacement so both
    sources apply the same duration and metadata checks.
    """
    from .deduplicator import clean_string, fuzzy_ratio, normalize_song_title, parse_sc_title

    clean_artist = clean_string(artist)
    clean_title = normalize_song_title(title)
    if not clean_title:
        return None

    best = None
    best_key = None
    for candidate in candidates or []:
        if candidate is None:
            continue
        if exclude_track_id and str(getattr(candidate, "track_id", "")) == str(exclude_track_id):
            continue
        duration = int(getattr(candidate, "duration_sec", 0) or 0)
        if duration <= min_duration_sec:
            continue

        raw_title = getattr(candidate, "title", "") or ""
        raw_artist = getattr(candidate, "artist", "") or ""
        parsed_artist, parsed_title = parse_sc_title(raw_title, raw_artist)
        title_score = max(
            fuzzy_ratio(clean_title, normalize_song_title(parsed_title)),
            fuzzy_ratio(clean_title, normalize_song_title(raw_title)),
        )
        artist_score = max(
            fuzzy_ratio(clean_artist, clean_string(parsed_artist)),
            fuzzy_ratio(clean_artist, clean_string(raw_artist)),
        ) if clean_artist else 0.0

        if title_score < 55.0:
            continue
        if clean_artist and artist_score < 40.0:
            continue

        score = title_score * 0.72 + artist_score * 0.28
        lowered = raw_title.lower()
        if any(word in lowered for word in ("remix", "slowed", "reverb", "nightcore", "sped up", "cover")):
            score -= 15.0
        key = (round(score, 3), duration)
        if best_key is None or key > best_key:
            best_key = key
            best = candidate
    return best


def find_soundcloud_full_version(backend, artist: str, title: str,
                                 min_duration_sec: int = PREVIEW_FULL_MIN_SEC,
                                 exclude_track_id: str = "") -> Optional[UnifiedTrack]:
    """Search SoundCloud for a non-preview upload of the same track."""
    if backend is None:
        return None
    queries = [f"{artist} {title}".strip() if artist else title.strip()]
    if artist and title:
        queries.append(f"{artist} - {title}".strip())
    for query in dict.fromkeys(q for q in queries if q):
        try:
            try:
                candidates = backend.search_tracks(query, limit=15)
            except TypeError:
                candidates = backend.search_tracks(query)
        except Exception:
            logger.debug("SoundCloud full-version search failed", exc_info=True)
            continue
        match = pick_full_version(candidates, artist, title, min_duration_sec, exclude_track_id)
        if match is not None:
            return match
    return None
