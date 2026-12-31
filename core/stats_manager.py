import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import List, Dict, Optional
from PyQt6.QtCore import QObject, pyqtSignal
from core.deduplicator import UnifiedTrack
from core.config import CONFIG_DIR

logger = logging.getLogger(__name__)

DB_DIR = CONFIG_DIR
DB_PATH = DB_DIR / "stats.db"

# A virtual, protected collection of all cached cloud and local likes.
# Listening statistics remain separate and are never deleted by this collection.
FAVORITES_PLAYLIST_ID = -1

def format_duration(seconds: int) -> str:
    """Format seconds into Russian human-readable time (e.g. '3 ч 24 мин' or '45 мин' or '12 сек')."""
    if seconds <= 0:
        return "0 сек"
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    rem_sec = seconds % 60

    if hours > 0:
        if minutes > 0:
            return f"{hours} ч {minutes} мин"
        return f"{hours} ч"
    if minutes > 0:
        return f"{minutes} мин"
    return f"{rem_sec} сек"

class StatsManager(QObject):
    favorite_changed = pyqtSignal(object, bool)
    history_changed = pyqtSignal()
    playlists_changed = pyqtSignal()
    _instance = None

    @classmethod
    def get_instance(cls):
        if cls._instance is None:
            cls._instance = StatsManager()
        return cls._instance

    def __init__(self, db_path: Optional[Path] = None):
        super().__init__()
        self.db_path = db_path or DB_PATH
        self._favorites_lock = threading.RLock()
        self._favorites_cache = None
        self._favorite_ids = None
        self._favorite_id_any = set()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connection(self):
        conn = sqlite3.connect(str(self.db_path), timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            yield conn
        finally:
            conn.close()

    def _init_db(self):
        with self._connection() as conn:
            cursor = conn.cursor()
            # WAL keeps reads (history, stats) from blocking behind the single
            # background writer and avoids "database is locked" hitches.
            cursor.execute("PRAGMA journal_mode=WAL")
            # Tracks listening statistics
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS track_plays (
                    track_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    artist TEXT NOT NULL,
                    play_count INTEGER DEFAULT 1,
                    total_duration_sec INTEGER DEFAULT 0,
                    last_played INTEGER,
                    source TEXT NOT NULL DEFAULT 'unknown',
                    cover_url TEXT,
                    duration_sec INTEGER DEFAULT 0,
                    stream_url TEXT,
                    PRIMARY KEY (source, track_id)
                )
            """)
            # Artists listening statistics
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS artist_listening (
                    artist TEXT PRIMARY KEY,
                    total_duration_sec INTEGER DEFAULT 0,
                    play_count INTEGER DEFAULT 1,
                    last_played INTEGER
                )
            """)
            # Local favorites (supports SoundCloud + offline favorites).
            # The key is (source, track_id): numeric ids from different services
            # can collide, and a single-key table silently overwrote likes.
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS local_favorites (
                    track_id TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    artist TEXT NOT NULL,
                    duration_sec INTEGER DEFAULT 0,
                    cover_url TEXT,
                    added_at INTEGER,
                    stream_url TEXT,
                    fallback_stream_url TEXT DEFAULT '',
                    fallback_source TEXT DEFAULT '',
                    PRIMARY KEY (source, track_id)
                )
            """)
            # Recent searches history
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS recent_searches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    query TEXT UNIQUE NOT NULL,
                    created_at INTEGER
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS favorite_removals (
                    track_id TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (track_id, source)
                )
            """)
            existing_fav = {row[1] for row in cursor.execute("PRAGMA table_info(local_favorites)")}
            for name, declaration in (("source", "TEXT NOT NULL DEFAULT ''"),
                                      ("fallback_stream_url", "TEXT DEFAULT ''"),
                                      ("fallback_source", "TEXT DEFAULT ''")):
                if name not in existing_fav:
                    cursor.execute(f"ALTER TABLE local_favorites ADD COLUMN {name} {declaration}")
            existing = {row[1] for row in cursor.execute("PRAGMA table_info(track_plays)")}
            for name, declaration in (("duration_sec", "INTEGER DEFAULT 0"), ("stream_url", "TEXT DEFAULT ''")):
                if name not in existing:
                    cursor.execute(f"ALTER TABLE track_plays ADD COLUMN {name} {declaration}")
            self._migrate_track_plays_schema(cursor)
            self._migrate_favorites_schema(cursor)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS play_history (
                    track_id TEXT NOT NULL, source TEXT NOT NULL, title TEXT NOT NULL,
                    artist TEXT NOT NULL, duration_sec INTEGER, cover_url TEXT,
                    stream_url TEXT, last_played REAL NOT NULL,
                    PRIMARY KEY (source, track_id)
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS playlists (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    cover_path TEXT DEFAULT ''
                )
            """)
            existing_playlists = {row[1] for row in cursor.execute("PRAGMA table_info(playlists)")}
            if "cover_path" not in existing_playlists:
                cursor.execute("ALTER TABLE playlists ADD COLUMN cover_path TEXT DEFAULT ''")
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS playlist_meta (
                    playlist_id INTEGER PRIMARY KEY,
                    cover_path TEXT DEFAULT ''
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS playlist_tracks (
                    playlist_id INTEGER NOT NULL, source TEXT NOT NULL, track_id TEXT NOT NULL,
                    title TEXT NOT NULL, artist TEXT NOT NULL, duration_sec INTEGER,
                    cover_url TEXT, stream_url TEXT, position INTEGER NOT NULL,
                    PRIMARY KEY (playlist_id, source, track_id),
                    FOREIGN KEY (playlist_id) REFERENCES playlists(id) ON DELETE CASCADE
                )
            """)
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_history_last_played ON play_history(last_played DESC)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_track_plays_rank ON track_plays(play_count DESC, total_duration_sec DESC)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_artist_rank ON artist_listening(total_duration_sec DESC)")
            conn.commit()

    @staticmethod
    def _table_sql(cursor, name):
        row = cursor.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
        return " ".join((row[0] or "").lower().split()) if row else ""

    def _migrate_track_plays_schema(self, cursor):
        """Upgrade single-key track_plays table to (source, track_id)."""
        if "primary key (source, track_id)" not in self._table_sql(cursor, "track_plays"):
            cursor.execute("ALTER TABLE track_plays RENAME TO track_plays_legacy")
            cursor.execute("""
                CREATE TABLE track_plays (
                    track_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    artist TEXT NOT NULL,
                    play_count INTEGER DEFAULT 1,
                    total_duration_sec INTEGER DEFAULT 0,
                    last_played INTEGER,
                    source TEXT NOT NULL DEFAULT 'unknown',
                    cover_url TEXT,
                    duration_sec INTEGER DEFAULT 0,
                    stream_url TEXT,
                    PRIMARY KEY (source, track_id)
                )
            """)
            cursor.execute("""
                INSERT OR REPLACE INTO track_plays
                    (track_id, title, artist, play_count, total_duration_sec,
                     last_played, source, cover_url, duration_sec, stream_url)
                SELECT track_id, title, artist, COALESCE(play_count, 1),
                       COALESCE(total_duration_sec, 0), last_played,
                       COALESCE(NULLIF(source, ''), 'unknown'), cover_url,
                       COALESCE(duration_sec, 0), stream_url
                FROM track_plays_legacy
            """)
            cursor.execute("DROP TABLE track_plays_legacy")

    def _migrate_favorites_schema(self, cursor):
        """Upgrade single-key favorites/removals tables to (source, track_id)."""
        if "primary key (source, track_id)" not in self._table_sql(cursor, "local_favorites"):
            cursor.execute("ALTER TABLE local_favorites RENAME TO local_favorites_legacy")
            cursor.execute("""
                CREATE TABLE local_favorites (
                    track_id TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    artist TEXT NOT NULL,
                    duration_sec INTEGER DEFAULT 0,
                    cover_url TEXT,
                    added_at INTEGER,
                    stream_url TEXT,
                    fallback_stream_url TEXT DEFAULT '',
                    fallback_source TEXT DEFAULT '',
                    PRIMARY KEY (source, track_id)
                )
            """)
            cursor.execute("""
                INSERT OR REPLACE INTO local_favorites
                    (track_id, source, title, artist, duration_sec, cover_url, added_at,
                     stream_url, fallback_stream_url, fallback_source)
                SELECT track_id, COALESCE(NULLIF(source, ''), 'unknown'), title, artist,
                       duration_sec, cover_url, added_at, stream_url,
                       COALESCE(fallback_stream_url, ''), COALESCE(fallback_source, '')
                FROM local_favorites_legacy ORDER BY added_at ASC
            """)
            cursor.execute("DROP TABLE local_favorites_legacy")

        if "primary key (track_id, source)" not in self._table_sql(cursor, "favorite_removals"):
            cursor.execute("ALTER TABLE favorite_removals RENAME TO favorite_removals_legacy")
            cursor.execute("""
                CREATE TABLE favorite_removals (
                    track_id TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (track_id, source)
                )
            """)
            # An old tombstone has no source, so it applies to every service.
            cursor.execute("""
                INSERT OR IGNORE INTO favorite_removals (track_id, source)
                SELECT track_id, '' FROM favorite_removals_legacy
            """)
            cursor.execute("DROP TABLE favorite_removals_legacy")

    # --- Tracking ---
    def record_play(self, track: UnifiedTrack, listened_sec: int):
        """Record track and artist play stats if listened > 15 seconds."""
        if not track or listened_sec < 15:
            return

        now = int(time.time())
        with self._connection() as conn:
            cursor = conn.cursor()
            # Update track plays
            src = track.source or "unknown"
            cursor.execute("""
                INSERT INTO track_plays (track_id, title, artist, play_count, total_duration_sec, last_played, source, cover_url, duration_sec, stream_url)
                VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source, track_id) DO UPDATE SET
                    play_count = play_count + 1,
                    total_duration_sec = total_duration_sec + ?,
                    title = excluded.title,
                    artist = excluded.artist,
                    duration_sec = excluded.duration_sec,
                    stream_url = excluded.stream_url,
                    last_played = ?,
                    cover_url = COALESCE(excluded.cover_url, cover_url)
            """, (track.track_id, track.title, track.artist, listened_sec, now, src, track.cover_url,
                  track.duration_sec, track.stream_url, listened_sec, now))

            # Update artist listening
            primary_artist = track.artist.split(",")[0].strip() if track.artist else "Unknown"
            cursor.execute("""
                INSERT INTO artist_listening (artist, total_duration_sec, play_count, last_played)
                VALUES (?, ?, 1, ?)
                ON CONFLICT(artist) DO UPDATE SET
                    total_duration_sec = total_duration_sec + ?,
                    play_count = play_count + 1,
                    last_played = ?
            """, (primary_artist, listened_sec, now, listened_sec, now))
            conn.commit()
        self.history_changed.emit()

    def record_recent(self, track: UnifiedTrack):
        """Only called after the decoder actually starts a track, never with mock data."""
        if not track:
            return
        with self._connection() as conn:
            conn.execute("""
                INSERT INTO play_history VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source, track_id) DO UPDATE SET
                    title=excluded.title, artist=excluded.artist, duration_sec=excluded.duration_sec,
                    cover_url=excluded.cover_url, stream_url=excluded.stream_url,
                    last_played=excluded.last_played
            """, (track.track_id, track.source, track.title, track.artist, track.duration_sec,
                  track.cover_url, track.stream_url, time.time()))
            conn.commit()
        self.history_changed.emit()

    def get_recent_tracks(self, limit: int = 20) -> List[UnifiedTrack]:
        with self._connection() as conn:
            rows = conn.execute("SELECT * FROM play_history ORDER BY last_played DESC LIMIT ?", (limit,)).fetchall()
            return [UnifiedTrack(track_id=r["track_id"], title=r["title"], artist=r["artist"],
                                 duration_sec=r["duration_sec"] or 0, source=r["source"],
                                 cover_url=r["cover_url"] or "", stream_url=r["stream_url"] or "") for r in rows]

    def get_top_artists(self, limit: int = 50) -> List[Dict]:
        with self._connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT artist, total_duration_sec, play_count
                FROM artist_listening
                ORDER BY total_duration_sec DESC, play_count DESC
                LIMIT ?
            """, (limit,))
            rows = cursor.fetchall()
            return [
                {
                    "artist": r["artist"],
                    "total_duration_sec": r["total_duration_sec"],
                    "formatted_time": format_duration(r["total_duration_sec"]),
                    "play_count": r["play_count"]
                }
                for r in rows
            ]

    def get_top_tracks(self, limit: int = 50) -> List[Dict]:
        with self._connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT track_id, title, artist, play_count, total_duration_sec, source, cover_url, duration_sec, stream_url
                FROM track_plays
                ORDER BY play_count DESC, total_duration_sec DESC
                LIMIT ?
            """, (limit,))
            rows = cursor.fetchall()
            return [
                {
                    "track_id": r["track_id"],
                    "title": r["title"],
                    "artist": r["artist"],
                    "play_count": r["play_count"],
                    "total_duration_sec": r["total_duration_sec"],
                    "source": r["source"],
                    "cover_url": r["cover_url"]
                    , "duration_sec": r["duration_sec"], "stream_url": r["stream_url"]
                }
                for r in rows
            ]

    # --- Favorites ---
    def add_favorite(self, track: UnifiedTrack) -> None:
        now = int(time.time())
        fallback_url = getattr(track, "fallback_stream_url", "") or ""
        fallback_src = getattr(track, "fallback_source", "") or ""
        source = str(getattr(track, "source", "") or "")
        track_id = str(track.track_id)
        with self._favorites_lock:
            with self._connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "DELETE FROM favorite_removals WHERE track_id=? AND (source=? OR source='')",
                    (track_id, source))
                cursor.execute("""
                    INSERT INTO local_favorites (track_id, source, title, artist, duration_sec, cover_url, added_at, stream_url, fallback_stream_url, fallback_source)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source, track_id) DO UPDATE SET
                        title = excluded.title,
                        artist = excluded.artist,
                        duration_sec = excluded.duration_sec,
                        stream_url = excluded.stream_url,
                        cover_url = COALESCE(excluded.cover_url, cover_url),
                        fallback_stream_url = CASE WHEN excluded.fallback_stream_url != '' THEN excluded.fallback_stream_url ELSE local_favorites.fallback_stream_url END,
                        fallback_source = CASE WHEN excluded.fallback_source != '' THEN excluded.fallback_source ELSE local_favorites.fallback_source END
                """, (track_id, source, track.title, track.artist, track.duration_sec, track.cover_url, now, track.stream_url, fallback_url, fallback_src))
                conn.commit()
            self._favorites_cache = None
            if self._favorite_ids is not None:
                self._favorite_ids.add((source, track_id))
                self._favorite_id_any.add(track_id)
        self.favorite_changed.emit(track, True)

    def remove_favorite(self, track_id: str, *, source=None, tombstone: bool = True) -> None:
        """Remove a local like.

        ``tombstone=False`` is used when the remote unlike still has to be
        confirmed: the removal must not permanently block a later import if the
        account still reports the track as liked.
        """
        track_id = str(track_id)
        with self._favorites_lock:
            with self._connection() as conn:
                cursor = conn.cursor()
                if source is None:
                    sources = [row[0] for row in cursor.execute(
                        "SELECT source FROM local_favorites WHERE track_id = ?", (track_id,))]
                    cursor.execute("DELETE FROM local_favorites WHERE track_id = ?", (track_id,))
                    if not sources and tombstone:
                        sources = [""]
                else:
                    sources = [str(source)]
                    cursor.execute(
                        "DELETE FROM local_favorites WHERE track_id = ? AND source = ?",
                        (track_id, sources[0]))
                if tombstone:
                    for removed_source in set(sources):
                        cursor.execute(
                            "INSERT OR IGNORE INTO favorite_removals (track_id, source) VALUES (?, ?)",
                            (track_id, removed_source))
                conn.commit()
            self._favorites_cache = None
            if self._favorite_ids is not None:
                for removed_source in set(sources):
                    self._favorite_ids.discard((removed_source, track_id))
                self._favorite_id_any = {tid for (_src, tid) in self._favorite_ids}
        self.favorite_changed.emit(track_id, False)

    def confirm_removal(self, track_id: str, source=None) -> None:
        """Record a confirmed remote unlike so cloud import does not resurrect it."""
        try:
            with self._favorites_lock:
                with self._connection() as conn:
                    conn.execute(
                        "INSERT OR IGNORE INTO favorite_removals (track_id, source) VALUES (?, ?)",
                        (str(track_id), str(source or "")))
                    conn.commit()
        except sqlite3.Error:
            logger.exception("Не удалось записать подтверждённое удаление лайка")

    def _load_favorite_ids(self):
        """Called under the cache lock; heart buttons must not open N SQL connections."""
        if self._favorite_ids is None:
            with self._connection() as conn:
                self._favorite_ids = {(str(row[0]), str(row[1])) for row in conn.execute(
                    "SELECT source, track_id FROM local_favorites")}
                self._favorite_id_any = {track_id for (_source, track_id) in self._favorite_ids}

    def is_favorite(self, track_id: str, source=None) -> bool:
        with self._favorites_lock:
            self._load_favorite_ids()
            track_id = str(track_id)
            if source is not None:
                return (str(source), track_id) in self._favorite_ids
            return track_id in self._favorite_id_any

    def get_favorite_count(self) -> int:
        with self._favorites_lock:
            self._load_favorite_ids()
            return len(self._favorite_ids)

    def get_favorites(self) -> List[UnifiedTrack]:
        return self.get_local_favorites()

    def get_local_favorites(self) -> List[UnifiedTrack]:
        with self._favorites_lock:
            if self._favorites_cache is None:
                with self._connection() as conn:
                    rows = conn.execute("""
                        SELECT track_id, title, artist, duration_sec, source, cover_url, stream_url,
                               fallback_stream_url, fallback_source
                        FROM local_favorites
                        ORDER BY added_at DESC
                    """).fetchall()
                tracks = []
                for r in rows:
                    t = UnifiedTrack(
                        track_id=str(r["track_id"]), title=r["title"], artist=r["artist"],
                        duration_sec=r["duration_sec"] or 0, source=r["source"],
                        cover_url=r["cover_url"] or "", stream_url=r["stream_url"] or "",
                    )
                    t.fallback_stream_url = r["fallback_stream_url"] or ""
                    t.fallback_source = r["fallback_source"] or ""
                    tracks.append(t)
                self._favorites_cache = tracks
                self._favorite_ids = {(str(track.source), str(track.track_id))
                                      for track in self._favorites_cache}
                self._favorite_id_any = {str(track.track_id) for track in self._favorites_cache}
            # Callers may replace/reorder their list, never the shared cache.
            return list(self._favorites_cache)

    def import_cloud_favorites(self, tracks: List[UnifiedTrack]) -> bool:
        """Cache real cloud likes, respecting pending/offline user removals."""
        with self._favorites_lock:
            imported_ids = set()
            with self._connection() as conn:
                removed = {(str(row[1]), str(row[0])) for row in conn.execute(
                    "SELECT track_id, source FROM favorite_removals")}
                now = int(time.time())
                for track in tracks:
                    track_id = str(track.track_id)
                    source = str(getattr(track, "source", "") or "")
                    if (source, track_id) in removed or ("", track_id) in removed:
                        continue
                    imported_ids.add((source, track_id))
                    conn.execute("""
                        INSERT INTO local_favorites (track_id, source, title, artist, duration_sec, cover_url, added_at, stream_url)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(source, track_id) DO UPDATE SET title=excluded.title, artist=excluded.artist,
                            cover_url=excluded.cover_url, duration_sec=excluded.duration_sec,
                            stream_url=excluded.stream_url
                        WHERE local_favorites.title IS NOT excluded.title
                            OR local_favorites.artist IS NOT excluded.artist
                            OR local_favorites.cover_url IS NOT excluded.cover_url
                            OR local_favorites.duration_sec IS NOT excluded.duration_sec
                            OR local_favorites.stream_url IS NOT excluded.stream_url
                    """, (track_id, source, track.title, track.artist, track.duration_sec,
                          track.cover_url, now, track.stream_url))
                changed = conn.total_changes > 0
                conn.commit()
            if changed:
                self._favorites_cache = None
                if self._favorite_ids is not None:
                    self._favorite_ids.update(imported_ids)
                    self._favorite_id_any.update(tid for (_src, tid) in imported_ids)
        if changed:
            self.favorite_changed.emit(None, True)
        return changed

    def sync_and_deduplicate_favorites(self, cloud_tracks=None) -> int:
        """
        Synchronizes Yandex Music and SoundCloud favorites with deduplication.
        Liked tracks in Yandex and SoundCloud representing the same song are merged,
        attaching SoundCloud stream as fallback rather than duplicating in the library.
        """
        from .deduplicator import is_duplicate_song, parse_sc_title
        with self._favorites_lock:
            if cloud_tracks:
                self.import_cloud_favorites(cloud_tracks)

            favs = self.get_local_favorites()
            ym_tracks = [t for t in favs if t.source != "soundcloud"]
            sc_tracks = [t for t in favs if t.source == "soundcloud"]

            merged_count = 0
            updates_ym = []

            rust_matches = None
            if sc_tracks and ym_tracks:
                try:
                    import cat_audio_core
                    if hasattr(cat_audio_core, "match_track_pairs"):
                        queries = []
                        for sc in sc_tracks:
                            p_art, p_title = parse_sc_title(sc.title, sc.artist)
                            dur = int(sc.duration_sec or 0)
                            queries.append((sc.title or "", sc.artist or "", dur))
                            queries.append((p_title or "", p_art or "", dur))
                        targets = [
                            (ym.title or "", ym.artist or "", ym.title or "", ym.artist or "", int(ym.duration_sec or 0))
                            for ym in ym_tracks
                        ]
                        rust_matches = cat_audio_core.match_track_pairs(queries, targets, False)
                except Exception:
                    rust_matches = None

            for idx, sc in enumerate(sc_tracks):
                sc_id = str(sc.track_id)
                matched_ym = None
                if rust_matches is not None:
                    m_idx = rust_matches[idx * 2]
                    if m_idx is None:
                        m_idx = rust_matches[idx * 2 + 1]
                    if m_idx is not None:
                        matched_ym = ym_tracks[m_idx]
                else:
                    p_art, p_title = parse_sc_title(sc.title, sc.artist)
                    for ym in ym_tracks:
                        if is_duplicate_song(ym.title, ym.duration_sec, sc.title, sc.duration_sec, ym.artist, sc.artist) or \
                           is_duplicate_song(ym.title, ym.duration_sec, p_title, sc.duration_sec, ym.artist, p_art):
                            matched_ym = ym
                            break
                if matched_ym:
                    stream = sc.stream_url or getattr(matched_ym, "fallback_stream_url", "")
                    if not stream and sc_id:
                        stream = f"https://api-v2.soundcloud.com/tracks/{sc_id}"
                    # Attach SoundCloud stream as reliable backup to YM track without deleting SC track
                    updates_ym.append((stream, "SoundCloud", str(matched_ym.track_id), str(matched_ym.source or "unknown")))
                    merged_count += 1

            if updates_ym:
                with self._connection() as conn:
                    for stream, src_name, ym_id, ym_src in updates_ym:
                        conn.execute("""
                            UPDATE local_favorites
                            SET fallback_stream_url = ?, fallback_source = ?
                            WHERE track_id = ? AND source = ?
                        """, (stream, src_name, ym_id, ym_src))
                    conn.commit()
                self._favorites_cache = None
                self._favorite_ids = None
                self._favorite_id_any = set()

        if merged_count > 0:
            self.favorite_changed.emit(None, True)
        return merged_count

    def set_fallback_streams(self, updates: List[tuple]) -> None:
        """Thread-safe batch update of fallback stream URLs in local_favorites."""
        if not updates:
            return
        with self._favorites_lock:
            with self._connection() as conn:
                for stream, src_name, track_id, source in updates:
                    conn.execute("""
                        UPDATE local_favorites
                        SET fallback_stream_url = ?, fallback_source = ?
                        WHERE track_id = ? AND source = ?
                    """, (stream, src_name, str(track_id), str(source or "yandex")))
                conn.commit()
            self._favorites_cache = None
            self._favorite_ids = None
            self._favorite_id_any = set()

    def add_imported_sc_tracks(self, tracks: List[UnifiedTrack]) -> int:
        """Batch inserts imported SoundCloud tracks into local favorites without wiping existing tracks."""
        if not tracks:
            return 0
        with self._favorites_lock:
            added = 0
            with self._connection() as conn:
                removed = {
                    (str(r["source"] or ""), str(r["track_id"]))
                    for r in conn.execute("SELECT source, track_id FROM favorite_removals")
                }
                now = int(time.time())
                for t in tracks:
                    track_id = str(t.track_id)
                    if ("soundcloud", track_id) in removed or ("", track_id) in removed:
                        continue
                    conn.execute("""
                        INSERT INTO local_favorites (track_id, title, artist, duration_sec, source, cover_url, added_at, stream_url, fallback_stream_url, fallback_source)
                        VALUES (?, ?, ?, ?, 'soundcloud', ?, ?, ?, ?, ?)
                        ON CONFLICT(source, track_id) DO UPDATE SET
                            title=excluded.title, artist=excluded.artist,
                            duration_sec=excluded.duration_sec, cover_url=excluded.cover_url,
                            stream_url=excluded.stream_url
                    """, (track_id, t.title, t.artist, t.duration_sec, t.cover_url, now, t.stream_url,
                          getattr(t, "fallback_stream_url", ""), getattr(t, "fallback_source", "")))
                    added += 1
                conn.commit()
            self._favorites_cache = None
            self._favorite_ids = None
            self._favorite_id_any = set()
        if added > 0:
            self.favorite_changed.emit(None, True)
        return added

    def get_summary(self):
        favorites = self.get_favorite_count()
        with self._connection() as conn:
            row = conn.execute("SELECT COALESCE(SUM(total_duration_sec),0), COALESCE(SUM(play_count),0) FROM track_plays").fetchone()
            return {"listened_sec": row[0], "play_count": row[1], "favorites": favorites}

    # --- Recent Searches ---
    def add_recent_search(self, query: str):
        q = query.strip()
        if not q:
            return
        now = int(time.time())
        with self._connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO recent_searches (query, created_at)
                VALUES (?, ?)
                ON CONFLICT(query) DO UPDATE SET created_at = ?
            """, (q, now, now))
            conn.commit()

    def get_recent_searches(self, filter_text: str = "", limit: int = 15) -> List[str]:
        q = filter_text.strip().casefold()
        with self._connection() as conn:
            cursor = conn.cursor()
            if q:
                # SQLite LOWER/LIKE do not fold Cyrillic. INSTR also treats
                # percent/underscore literally, as users expect in this field.
                conn.create_function("casefold", 1, lambda text: str(text or "").casefold(), deterministic=True)
                cursor.execute("""
                    SELECT query FROM recent_searches
                    WHERE INSTR(casefold(query), ?) > 0
                    ORDER BY created_at DESC, id DESC
                    LIMIT ?
                """, (q, limit))
            else:
                cursor.execute("""
                    SELECT query FROM recent_searches
                    ORDER BY created_at DESC, id DESC
                    LIMIT ?
                """, (limit,))
            return [r["query"] for r in cursor.fetchall()]

    def delete_recent_search(self, query: str):
        with self._connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM recent_searches WHERE query = ?", (query.strip(),))
            conn.commit()

    def clear_recent_searches(self):
        with self._connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM recent_searches")
            conn.commit()

    # --- Real, persistent local playlists (available without an account) ---
    @staticmethod
    def _playlist_covers_dir() -> Path:
        covers_dir = CONFIG_DIR / "playlist_covers"
        covers_dir.mkdir(parents=True, exist_ok=True)
        return covers_dir

    def _safe_unlink_cover(self, path_str: str):
        if not path_str:
            return
        try:
            target = Path(path_str).resolve()
            covers_dir = self._playlist_covers_dir().resolve()
            if target.is_file() and (covers_dir == target.parent or covers_dir in target.parents):
                target.unlink(missing_ok=True)
        except OSError:
            logger.debug("Не удалось удалить файл обложки плейлиста: %s", path_str, exc_info=True)

    @staticmethod
    def _collect_cover_urls(cover_values, max_covers: int = 8) -> List[str]:
        non_empty = [str(u).strip() for u in cover_values if u and str(u).strip()]
        if not non_empty:
            return []
        target = min(len(non_empty), max(0, int(max_covers)))
        result: List[str] = []
        seen = set()
        for url in non_empty:
            if url not in seen:
                seen.add(url)
                result.append(url)
                if len(result) >= target:
                    return result
        for url in non_empty:
            result.append(url)
            if len(result) >= target:
                break
        return result

    def _get_custom_cover_path_in_conn(self, conn, playlist_id: int) -> str:
        if playlist_id == FAVORITES_PLAYLIST_ID:
            row = conn.execute(
                "SELECT cover_path FROM playlist_meta WHERE playlist_id=?",
                (playlist_id,),
            ).fetchone()
            return str(row[0] or "") if row else ""
        row = conn.execute(
            "SELECT cover_path FROM playlists WHERE id=?",
            (playlist_id,),
        ).fetchone()
        if row and row[0]:
            return str(row[0])
        meta = conn.execute(
            "SELECT cover_path FROM playlist_meta WHERE playlist_id=?",
            (playlist_id,),
        ).fetchone()
        return str(meta[0] or "") if meta else ""

    def set_playlist_cover(self, playlist_id: int, image_source_path: str) -> str:
        from PIL import Image, ImageOps

        src = Path(image_source_path)
        if not src.is_file():
            raise FileNotFoundError(f"Файл изображения не найден: {image_source_path}")
        dest_dir = self._playlist_covers_dir()
        dest_path = dest_dir / f"playlist_{playlist_id}_{int(time.time() * 1000)}.png"
        with Image.open(src) as original:
            image = ImageOps.exif_transpose(original).convert("RGBA")
            image.thumbnail((512, 512), Image.Resampling.LANCZOS)
            image.save(dest_path, format="PNG")

        old_path = ""
        with self._connection() as conn:
            old_path = self._get_custom_cover_path_in_conn(conn, playlist_id)
            if playlist_id == FAVORITES_PLAYLIST_ID:
                conn.execute(
                    """
                    INSERT INTO playlist_meta (playlist_id, cover_path)
                    VALUES (?, ?)
                    ON CONFLICT(playlist_id) DO UPDATE SET cover_path=excluded.cover_path
                    """,
                    (playlist_id, str(dest_path)),
                )
            else:
                if not conn.execute("SELECT 1 FROM playlists WHERE id=?", (playlist_id,)).fetchone():
                    self._safe_unlink_cover(str(dest_path))
                    raise ValueError("Плейлист не найден.")
                conn.execute(
                    "UPDATE playlists SET cover_path=? WHERE id=?",
                    (str(dest_path), playlist_id),
                )
            conn.commit()
        if old_path and old_path != str(dest_path):
            self._safe_unlink_cover(old_path)
        self.playlists_changed.emit()
        return str(dest_path)

    def clear_playlist_cover(self, playlist_id: int):
        old_path = ""
        with self._connection() as conn:
            old_path = self._get_custom_cover_path_in_conn(conn, playlist_id)
            if playlist_id == FAVORITES_PLAYLIST_ID:
                conn.execute(
                    """
                    INSERT INTO playlist_meta (playlist_id, cover_path)
                    VALUES (?, '')
                    ON CONFLICT(playlist_id) DO UPDATE SET cover_path=''
                    """,
                    (playlist_id,),
                )
            else:
                conn.execute(
                    "UPDATE playlists SET cover_path='' WHERE id=?",
                    (playlist_id,),
                )
                conn.execute("DELETE FROM playlist_meta WHERE playlist_id=?", (playlist_id,))
            conn.commit()
        self._safe_unlink_cover(old_path)
        self.playlists_changed.emit()

    def get_playlist_cover_info(self, playlist_id: int, max_covers: int = 8, pool_limit: int = 16) -> dict:
        with self._connection() as conn:
            custom_path = self._get_custom_cover_path_in_conn(conn, playlist_id)
            if custom_path and not Path(custom_path).is_file():
                custom_path = ""
            if playlist_id == FAVORITES_PLAYLIST_ID:
                rows = conn.execute(
                    "SELECT cover_url FROM local_favorites ORDER BY added_at DESC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT cover_url FROM playlist_tracks WHERE playlist_id=? ORDER BY position",
                    (playlist_id,),
                ).fetchall()
        raw_urls = [r[0] for r in rows]
        cover_pool: List[str] = []
        seen = set()
        for u in raw_urls:
            s = str(u or "").strip()
            if s and s not in seen:
                seen.add(s)
                cover_pool.append(s)
                if len(cover_pool) >= max(0, int(pool_limit)):
                    break
        return {
            "custom_path": custom_path,
            "track_cover_urls": self._collect_cover_urls(raw_urls, max_covers=max_covers),
            "cover_pool": cover_pool,
        }

    def rename_playlist(self, playlist_id: int, new_title: str) -> bool:
        if playlist_id == FAVORITES_PLAYLIST_ID:
            return False
        title = str(new_title or "").strip()
        if not title:
            return False
        with self._connection() as conn:
            cursor = conn.execute("UPDATE playlists SET title=? WHERE id=?", (title, playlist_id))
            updated = cursor.rowcount > 0
            conn.commit()
        if updated:
            self.playlists_changed.emit()
        return updated

    def create_playlist(self, title: str) -> int:
        title = title.strip()
        if not title:
            raise ValueError("Введите название плейлиста.")
        with self._connection() as conn:
            cursor = conn.execute("INSERT INTO playlists(title, created_at) VALUES (?, ?)", (title, time.time()))
            playlist_id = cursor.lastrowid
            conn.commit()
        self.playlists_changed.emit()
        return playlist_id

    def get_playlists(self) -> List[Dict]:
        with self._connection() as conn:
            rows = [dict(r) for r in conn.execute("""
                SELECT p.id, p.title, COALESCE(p.cover_path, '') AS cover_path, COUNT(t.track_id) AS track_count
                FROM playlists p LEFT JOIN playlist_tracks t ON p.id=t.playlist_id
                GROUP BY p.id ORDER BY p.created_at DESC
            """)]
            urls_by_pid: Dict[int, List[str]] = {}
            if rows:
                for row in conn.execute(
                    "SELECT playlist_id, cover_url FROM playlist_tracks ORDER BY playlist_id, position"
                ):
                    urls_by_pid.setdefault(row[0], []).append(row[1])
            for r in rows:
                if r["cover_path"] and not Path(r["cover_path"]).is_file():
                    r["cover_path"] = ""
                raw = urls_by_pid.get(r["id"], [])
                r["cover_urls"] = self._collect_cover_urls(raw, max_covers=8)
                pool: List[str] = []
                seen = set()
                for u in raw:
                    s = str(u or "").strip()
                    if s and s not in seen:
                        seen.add(s)
                        pool.append(s)
                        if len(pool) >= 16:
                            break
                r["cover_pool"] = pool
            return rows

    def get_library_playlists(self) -> List[Dict]:
        fav_info = self.get_playlist_cover_info(FAVORITES_PLAYLIST_ID, max_covers=8, pool_limit=16)
        return [{
            "id": FAVORITES_PLAYLIST_ID,
            "title": "Любимые треки",
            "track_count": self.get_favorite_count(),
            "protected": True,
            "cover_path": fav_info["custom_path"],
            "cover_urls": fav_info["track_cover_urls"],
            "cover_pool": fav_info["cover_pool"],
        }, *[{**playlist, "protected": False} for playlist in self.get_playlists()]]

    def reorder_playlist_track(self, playlist_id: int, from_index: int, to_index: int) -> bool:
        if playlist_id == FAVORITES_PLAYLIST_ID:
            return False
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT source, track_id FROM playlist_tracks WHERE playlist_id=? ORDER BY position",
                (playlist_id,),
            ).fetchall()
            count = len(rows)
            if not (0 <= from_index < count and 0 <= to_index < count) or from_index == to_index:
                return False
            keys = [(r[0], r[1]) for r in rows]
            moved = keys.pop(from_index)
            keys.insert(to_index, moved)
            conn.executemany(
                "UPDATE playlist_tracks SET position=? WHERE playlist_id=? AND source=? AND track_id=?",
                [(idx, playlist_id, src, tid) for idx, (src, tid) in enumerate(keys)],
            )
            conn.commit()
        self.playlists_changed.emit()
        return True

    def add_to_playlist(self, playlist_id: int, track: UnifiedTrack) -> bool:
        with self._connection() as conn:
            if not conn.execute("SELECT 1 FROM playlists WHERE id=?", (playlist_id,)).fetchone():
                raise ValueError("Плейлист не найден.")
            position = conn.execute("SELECT COALESCE(MAX(position), -1)+1 FROM playlist_tracks WHERE playlist_id=?",
                                    (playlist_id,)).fetchone()[0]
            cursor = conn.execute("""
                INSERT OR IGNORE INTO playlist_tracks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (playlist_id, track.source, track.track_id, track.title, track.artist, track.duration_sec,
                  track.cover_url, track.stream_url, position))
            added = (cursor.rowcount or 0) > 0
            conn.commit()
        if added:
            self.playlists_changed.emit()
        return added

    def get_playlist_tracks(self, playlist_id: int) -> List[UnifiedTrack]:
        if playlist_id == FAVORITES_PLAYLIST_ID:
            return self.get_local_favorites()
        with self._connection() as conn:
            rows = conn.execute("SELECT * FROM playlist_tracks WHERE playlist_id=? ORDER BY position", (playlist_id,)).fetchall()
            return [UnifiedTrack(track_id=r["track_id"], title=r["title"], artist=r["artist"],
                                 duration_sec=r["duration_sec"] or 0, source=r["source"],
                                 cover_url=r["cover_url"] or "", stream_url=r["stream_url"] or "") for r in rows]

    def remove_from_playlist(self, playlist_id: int, track: UnifiedTrack):
        if playlist_id == FAVORITES_PLAYLIST_ID:
            return
        with self._connection() as conn:
            conn.execute("DELETE FROM playlist_tracks WHERE playlist_id=? AND source=? AND track_id=?",
                         (playlist_id, track.source, track.track_id))
            conn.commit()
        self.playlists_changed.emit()

    def delete_playlist(self, playlist_id: int):
        if playlist_id == FAVORITES_PLAYLIST_ID:
            return
        old_path = ""
        with self._connection() as conn:
            old_path = self._get_custom_cover_path_in_conn(conn, playlist_id)
            conn.execute("DELETE FROM playlists WHERE id=?", (playlist_id,))
            conn.execute("DELETE FROM playlist_meta WHERE playlist_id=?", (playlist_id,))
            conn.commit()
        self._safe_unlink_cover(old_path)
        self.playlists_changed.emit()
