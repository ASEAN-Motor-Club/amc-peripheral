import json
from sqlite_utils import Database
from datetime import datetime, timezone, timedelta

class RadioDB:
    def __init__(self, db_path: str):
        """Initialize the database and ensure tables exist."""
        self.db = Database(db_path)
        self.db.conn.execute("PRAGMA busy_timeout = 10000")
        # WAL mode: readers and writers don't block each other, and a stray
        # open write txn no longer starves readers (rollback-journal mode did).
        # WAL is persistent — set it every init; cheap no-op once enabled.
        try:
            self.db.conn.execute("PRAGMA journal_mode = WAL")
        except Exception:  # noqa: BLE001, S110 - keep rollback-journal as fallback
            pass
        self._ensure_tables()

    def _ensure_tables(self):
        """Ensure tables exist with proper structure. sqlite-utils will handle migrations/creation."""
        # Song Requests Table
        if "song_requests" not in self.db.table_names():
            # pyrefly: ignore [missing-attribute]
            self.db["song_requests"].create({
                "id": int,
                "discord_id": str,
                "song_title": str,
                "song_url": str,
                "requester_name": str,
                "requested_at": str
            }, pk="id")
            # pyrefly: ignore [missing-attribute]
            self.db["song_requests"].create_index(["discord_id"])
            # pyrefly: ignore [missing-attribute]
            self.db["song_requests"].create_index(["song_url"])

        # Song Likes Table
        if "song_likes" not in self.db.table_names():
            # pyrefly: ignore [missing-attribute]
            self.db["song_likes"].create({
                "id": int,
                "discord_id": str,
                "song_title": str,
                "song_url": str,
                "liked_at": str,
                "is_liked": int  # 1 for liked, 0 for disliked
            }, pk="id")
            # pyrefly: ignore [missing-attribute]
            self.db["song_likes"].create_index(["discord_id", "song_title"], unique=True)

        # User Language Preferences Table
        if "user_language_preferences" not in self.db.table_names():
            # pyrefly: ignore [missing-attribute]
            self.db["user_language_preferences"].create({
                "discord_id": str,
                "language": str,  # English, Chinese, Indonesian, Thai, Vietnamese, Japanese
                "updated_at": str
            }, pk="discord_id")

        # Auto-Queued Songs Table (for dedup tracking)
        if "auto_queued_songs" not in self.db.table_names():
            # pyrefly: ignore [missing-attribute]
            self.db["auto_queued_songs"].create({
                "id": int,
                "song_title": str,
                "queued_at": str,
            }, pk="id")
            # pyrefly: ignore [missing-attribute]
            self.db["auto_queued_songs"].create_index(["queued_at"])

        # Generated News Table
        if "generated_news" not in self.db.table_names():
            # pyrefly: ignore [missing-attribute]
            self.db["generated_news"].create({
                "id": int,
                "content": str,
                "audio_filename": str,
                "generated_at": str,
            }, pk="id")
            # pyrefly: ignore [missing-attribute]
            self.db["generated_news"].create_index(["generated_at"])

        # Generated Jingles Table
        if "generated_jingles" not in self.db.table_names():
            # pyrefly: ignore [missing-attribute]
            self.db["generated_jingles"].create({
                "id": int,
                "script": str,
                "audio_filename": str,
                "generated_at": str,
            }, pk="id")
            # pyrefly: ignore [missing-attribute]
            self.db["generated_jingles"].create_index(["generated_at"])

        # User Playlists Table
        if "user_playlists" not in self.db.table_names():
            # pyrefly: ignore [missing-attribute]
            self.db["user_playlists"].create({
                "id": int,
                "discord_id": str,
                "name": str,
                "created_at": str,
            }, pk="id")
            # pyrefly: ignore [missing-attribute]
            self.db["user_playlists"].create_index(["discord_id", "name"], unique=True)

        # Playlist Songs Table
        if "playlist_songs" not in self.db.table_names():
            # pyrefly: ignore [missing-attribute]
            self.db["playlist_songs"].create({
                "id": int,
                "playlist_id": int,
                "song_query": str,
                "song_title": str,
                "position": int,
                "added_at": str,
            }, pk="id")
            # pyrefly: ignore [missing-attribute]
            self.db["playlist_songs"].create_index(["playlist_id"])

        # Downloaded Songs Cache Table
        if "downloaded_songs" not in self.db.table_names():
            # pyrefly: ignore [missing-attribute]
            self.db["downloaded_songs"].create({
                "id": int,
                "video_id": str,
                "title": str,
                "duration": int,
                "local_path": str,
                "webpage_url": str,
                "file_size": int,
                "downloaded_at": str,
                "last_used_at": str,
            }, pk="id")
            # pyrefly: ignore [missing-attribute]
            self.db["downloaded_songs"].create_index(["video_id"], unique=True)

        # Song Plays Table (airtime log behind the "Top 10 Played" panel)
        if "song_plays" not in self.db.table_names():
            # pyrefly: ignore [missing-attribute]
            self.db["song_plays"].create({
                "id": int,
                "song_title": str,
                "played_at": str,
            }, pk="id")
            # pyrefly: ignore [missing-attribute]
            self.db["song_plays"].create_index(["played_at"])
            # pyrefly: ignore [missing-attribute]
            self.db["song_plays"].create_index(["song_title"])

        # Pending Proactive Song Offers Table
        if "pending_offers" not in self.db.table_names():
            # pyrefly: ignore [missing-attribute]
            self.db["pending_offers"].create({
                "id": int,
                "player_name": str,
                "songs_json": str,
                "created_at": str,
                "expires_at": str,
                "status": str,  # pending, accepted, declined, expired, failed
            }, pk="id")
            # pyrefly: ignore [missing-attribute]
            self.db["pending_offers"].create_index(["player_name", "status"])
            # pyrefly: ignore [missing-attribute]
            self.db["pending_offers"].create_index(["created_at"])

    def add_request(self, discord_id: str | None, song_title: str, song_url: str | None, requester_name: str) -> int | None:
        """Record a song request."""
        row = {
            "discord_id": str(discord_id) if discord_id else None,
            "song_title": song_title,
            "song_url": song_url,
            "requester_name": requester_name,
            "requested_at": datetime.now(timezone.utc).isoformat()
        }
        try:
            # pyrefly: ignore [missing-attribute]
            return self.db["song_requests"].insert(row).last_pk
        except Exception:
            return None

    def get_requests_by_user(self, discord_id: str, limit: int = 50) -> list[dict]:
        """Get recent requests by a specific user."""
        return list(self.db["song_requests"].rows_where(
            "discord_id = ?", [str(discord_id)], order_by="requested_at desc", limit=limit
        ))

    def get_requests_for_player(
        self,
        discord_id: str | None = None,
        requester_names: list[str] | None = None,
        limit: int = 50,
    ) -> list[dict]:
        """Get recent requests matching a player's discord_id or character names."""
        clauses: list[str] = []
        params: list[object] = []

        cleaned_id = str(discord_id).strip() if discord_id is not None else ""
        if cleaned_id:
            clauses.append("discord_id = ?")
            params.append(cleaned_id)

        cleaned_names = list(
            dict.fromkeys(
                name.strip().lower()
                for name in (requester_names or [])
                if isinstance(name, str) and name.strip()
            )
        )
        if cleaned_names:
            placeholders = ", ".join("?" for _ in cleaned_names)
            clauses.append(f"LOWER(TRIM(requester_name)) IN ({placeholders})")
            params.extend(cleaned_names)

        if not clauses:
            return []

        capped_limit = max(1, min(int(limit), 100))
        query = f"""
            SELECT id, discord_id, song_title, song_url, requester_name, requested_at
            FROM song_requests
            WHERE {" OR ".join(clauses)}
            ORDER BY requested_at DESC, id DESC
            LIMIT ?
        """
        params.append(capped_limit)
        return list(self.db.query(query, params))

    def get_top_requested_songs(
        self,
        limit: int = 10,
        since: str | None = None,
        exclude_requester: str | None = None,
    ) -> list[dict]:
        """Most frequently requested songs.

        ``since`` bounds the window (ISO timestamp) and ``exclude_requester``
        drops automated entries — DJ Annie's auto-queue writes a song_requests
        row under her own name, which would otherwise dominate the list.
        """
        clauses: list[str] = []
        params: list = []
        if since:
            clauses.append("requested_at >= ?")
            params.append(since)
        if exclude_requester:
            clauses.append("COALESCE(requester_name, '') != ?")
            params.append(exclude_requester)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        query = f"""
            SELECT song_title, song_url, COUNT(*) as request_count
            FROM song_requests
            {where}
            GROUP BY song_url, song_title
            ORDER BY request_count DESC, song_title ASC
            LIMIT ?
        """
        return list(self.db.query(query, params))

    def get_recent_requests(self, limit: int = 20) -> list[dict]:
        """Get the most recent song requests across all users."""
        return list(self.db["song_requests"].rows_where(
            order_by="requested_at desc", limit=limit
        ))

    def record_play(self, song_title: str, dedupe_seconds: int = 30) -> int | None:
        """Log one airing of ``song_title``.

        Debounced so the 10-second now-playing poll (or a bot restart
        mid-track) cannot log the same airing twice.
        """
        title = (song_title or "").strip()
        if not title:
            return None
        now = datetime.now(timezone.utc)
        cutoff = (now - timedelta(seconds=dedupe_seconds)).isoformat()
        try:
            recent = list(self.db.query(
                "SELECT 1 FROM song_plays WHERE song_title = ? AND played_at >= ? LIMIT 1",
                [title, cutoff],
            ))
            if recent:
                return None
            # pyrefly: ignore [missing-attribute]
            return self.db["song_plays"].insert({
                "song_title": title,
                "played_at": now.isoformat(),
            }).last_pk
        except Exception:
            return None

    def get_recent_plays(
        self, limit: int = 10, exclude_title: str | None = None
    ) -> list[dict]:
        """Most recent airings, newest first.

        ``exclude_title`` drops the track on air right now (it is already in the
        log), and back-to-back repeats of one title collapse so a rotation that
        plays a song twice does not eat two rows.
        """
        try:
            rows = list(self.db.query(
                "SELECT song_title, played_at FROM song_plays "
                "ORDER BY played_at DESC LIMIT ?",
                [max(limit * 4, 40)],
            ))
        except Exception:
            return []
        recent: list[dict] = []
        for row in rows:
            title = row["song_title"]
            if not title or title.lower().startswith("http"):
                # Unparsed cache filenames show up as "https:__youtu.be_…";
                # never render that as a song title.
                continue
            if exclude_title and title == exclude_title:
                continue
            if recent and recent[-1]["song_title"] == title:
                continue
            recent.append({"song_title": title, "played_at": row["played_at"]})
            if len(recent) >= limit:
                break
        return recent

    def get_top_played_songs(self, limit: int = 10, since: str | None = None) -> list[dict]:
        """Most-aired songs, most plays first."""
        where = "WHERE played_at >= ?" if since else ""
        params: list = [since, limit] if since else [limit]
        query = f"""
            SELECT song_title, COUNT(*) as play_count
            FROM song_plays
            {where}
            GROUP BY song_title
            ORDER BY play_count DESC, song_title ASC
            LIMIT ?
        """
        return list(self.db.query(query, params))

    def backfill_song_plays(self) -> int:
        """Seed the play log from queued-track history, once.

        Every row in ``song_requests`` is a track that was queued and aired
        (member request or DJ Annie auto-queue), so it is a valid play for
        history that predates the airtime log. No-op once the log has rows.
        """
        try:
            if list(self.db.query("SELECT 1 FROM song_plays LIMIT 1")):
                return 0
            with self.db.conn:
                cur = self.db.conn.execute(
                    """
                    INSERT INTO song_plays (song_title, played_at)
                    SELECT TRIM(song_title), requested_at
                    FROM song_requests
                    WHERE song_title IS NOT NULL AND TRIM(song_title) != ''
                    """
                )
            return cur.rowcount or 0
        except Exception:
            return 0

    def add_like(self, discord_id: str, song_title: str, song_url: str | None = None) -> int | None:
        """Add or restore a like for a song."""
        row = {
            "discord_id": str(discord_id),
            "song_title": song_title,
            "song_url": song_url,
            "liked_at": datetime.now(timezone.utc).isoformat(),
            "is_liked": 1
        }
        try:
            # pyrefly: ignore [missing-attribute]
            return self.db["song_likes"].upsert(row, pk=("discord_id", "song_title")).last_pk
        except Exception:
            return None

    def add_dislike(self, discord_id: str, song_title: str) -> bool:
        """Mark a song as disliked."""
        # We need to ensure the row exists because you can dislike without having liked it first?
        # Actually, let's keep it as an upsert to support independent dislikes.
        row = {
            "discord_id": str(discord_id),
            "song_title": song_title,
            "liked_at": datetime.now(timezone.utc).isoformat(),
            "is_liked": 0 # 0 for dislike
        }
        try:
            # pyrefly: ignore [missing-attribute]
            self.db["song_likes"].upsert(row, pk=("discord_id", "song_title"))
            return True
        except Exception:
            return False

    def get_likes_by_user(self, discord_id: str) -> list[dict]:
        """Get all songs liked by a user."""
        return list(self.db["song_likes"].rows_where(
            "discord_id = ?", [str(discord_id)], order_by="liked_at desc"
        ))

    def get_top_liked_songs(self, limit: int = 10) -> list[dict]:
        """Get songs with the most active likes."""
        query = """
            SELECT song_title, song_url, COUNT(*) as like_count
            FROM song_likes
            WHERE is_liked = 1
            GROUP BY song_title, song_url
            ORDER BY like_count DESC
            LIMIT ?
        """
        return list(self.db.query(query, [limit]))

    def get_song_like_count(self, song_title: str) -> int:
        """Get the number of active likes for a specific song."""
        result = list(self.db.query(
            "SELECT COUNT(*) as cnt FROM song_likes WHERE song_title = ? AND is_liked = 1",
            [song_title],
        ))
        return result[0]["cnt"] if result else 0

    def get_all_song_stats(self) -> list[dict]:
        """Get stats for all songs that have any likes or unlikes."""
        query = """
            SELECT 
                song_title, 
                SUM(CASE WHEN is_liked = 1 THEN 1 ELSE 0 END) as like_count,
                SUM(CASE WHEN is_liked = 0 THEN 1 ELSE 0 END) as dislike_count
            FROM song_likes
            GROUP BY song_title
            ORDER BY like_count DESC, dislike_count DESC
        """
        return list(self.db.query(query))

    def set_user_language(self, discord_id: str, language: str) -> bool:
        """Set or update user's preferred language."""
        row = {
            "discord_id": str(discord_id),
            "language": language,
            "updated_at": datetime.now(timezone.utc).isoformat()
        }
        try:
            # pyrefly: ignore [missing-attribute]
            self.db["user_language_preferences"].upsert(row, pk="discord_id")
            return True
        except Exception:
            return False

    def get_user_language(self, discord_id: str) -> str | None:
        """Get user's preferred language, returns None if not set."""
        rows = list(self.db["user_language_preferences"].rows_where(
            "discord_id = ?", [str(discord_id)]
        ))
        if rows:
            return rows[0]["language"]
        return None

    def add_auto_queue(self, song_title: str) -> int | None:
        """Record an auto-queued song for dedup tracking."""
        row = {
            "song_title": song_title,
            "queued_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            # pyrefly: ignore [missing-attribute]
            return self.db["auto_queued_songs"].insert(row).last_pk
        except Exception:
            return None

    def get_recent_auto_queued(self, hours: int = 24) -> list[dict]:
        """Get auto-queued songs from the last N hours."""
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        return list(self.db["auto_queued_songs"].rows_where(
            "queued_at > ?", [cutoff], order_by="queued_at desc"
        ))

    def add_news(self, content: str, audio_filename: str | None = None) -> int | None:
        """Record a generated news segment."""
        row = {
            "content": content,
            "audio_filename": audio_filename,
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            # pyrefly: ignore [missing-attribute]
            return self.db["generated_news"].insert(row).last_pk
        except Exception:
            return None

    def get_recent_news(self, limit: int = 5) -> list[dict]:
        """Get recent generated news segments."""
        return list(self.db["generated_news"].rows_where(
            order_by="generated_at desc", limit=limit
        ))

    def add_jingle(self, script: str, audio_filename: str | None = None) -> int | None:
        """Record a generated jingle."""
        row = {
            "script": script,
            "audio_filename": audio_filename,
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            # pyrefly: ignore [missing-attribute]
            return self.db["generated_jingles"].insert(row).last_pk
        except Exception:
            return None

    def get_recent_jingles(self, limit: int = 10) -> list[dict]:
        """Get recent generated jingles."""
        return list(self.db["generated_jingles"].rows_where(
            order_by="generated_at desc", limit=limit
        ))

    # --- User Playlists ---

    def create_playlist(self, discord_id: str, name: str) -> int:
        """Create a new playlist. Raises Exception if name already exists for this user."""
        normalized = name.strip().lower()
        row = {
            "discord_id": str(discord_id),
            "name": normalized,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            # pyrefly: ignore [missing-attribute]
            return self.db["user_playlists"].insert(row).last_pk
        except Exception:
            raise Exception(f"Playlist '{normalized}' already exists.")

    def delete_playlist(self, discord_id: str, name: str) -> bool:
        """Delete a playlist and all its songs. Returns True if found and deleted."""
        normalized = name.strip().lower()
        rows = list(self.db["user_playlists"].rows_where(
            "discord_id = ? AND name = ?", [str(discord_id), normalized]
        ))
        if not rows:
            return False
        playlist_id = rows[0]["id"]
        # Delete songs first — wrap in a txn so the DELETE commits immediately
        # (raw execute() opens a deferred txn that would otherwise sit holding
        # the write lock until some later with-conn block commits).
        with self.db.conn:
            self.db.execute("DELETE FROM playlist_songs WHERE playlist_id = ?", [playlist_id])
            # pyrefly: ignore [missing-attribute]
            self.db["user_playlists"].delete(playlist_id)
        return True

    def get_playlist_by_name(self, discord_id: str, name: str) -> dict | None:
        """Get a playlist by owner and name."""
        normalized = name.strip().lower()
        rows = list(self.db["user_playlists"].rows_where(
            "discord_id = ? AND name = ?", [str(discord_id), normalized]
        ))
        return rows[0] if rows else None

    def find_playlists_by_name(self, name: str) -> list[dict]:
        """Find playlists by name across ALL owners (shared play/view).

        Returns oldest-first; each row carries song_count.
        """
        normalized = name.strip().lower()
        query = """
            SELECT p.*, COUNT(s.id) as song_count
            FROM user_playlists p
            LEFT JOIN playlist_songs s ON s.playlist_id = p.id
            WHERE p.name = ?
            GROUP BY p.id
            ORDER BY p.created_at ASC
        """
        return list(self.db.query(query, [normalized]))

    def get_playlist_names(self) -> list[str]:
        """All distinct playlist names (any owner) — for autocomplete."""
        return [
            # pyrefly: ignore [missing-attribute]
            r["name"]
            for r in self.db["user_playlists"].rows_where(select="DISTINCT name")
        ]

    def get_playlists(self, discord_id: str) -> list[dict]:
        """Get all playlists for a user."""
        query = """
            SELECT p.*, COUNT(s.id) as song_count
            FROM user_playlists p
            LEFT JOIN playlist_songs s ON s.playlist_id = p.id
            WHERE p.discord_id = ?
            GROUP BY p.id
            ORDER BY p.created_at DESC
        """
        return list(self.db.query(query, [str(discord_id)]))

    def get_all_playlists(self) -> list[dict]:
        """Get all playlists across all owners with song counts."""
        query = """
            SELECT p.*, COUNT(s.id) as song_count
            FROM user_playlists p
            LEFT JOIN playlist_songs s ON s.playlist_id = p.id
            GROUP BY p.id
            ORDER BY p.created_at DESC
        """
        return list(self.db.query(query))

    def get_playlist_by_id(self, playlist_id: int) -> dict | None:
        """Get a playlist by primary key id."""
        rows = list(self.db["user_playlists"].rows_where("id = ?", [playlist_id]))
        return rows[0] if rows else None

    def delete_playlist_by_id(self, discord_id: str, playlist_id: int) -> bool:
        """Delete an owned playlist by id and all its songs."""
        pl = self.get_playlist_by_id(playlist_id)
        if not pl or str(pl["discord_id"]) != str(discord_id):
            return False
        with self.db.conn:
            self.db.execute("DELETE FROM playlist_songs WHERE playlist_id = ?", [playlist_id])
            # pyrefly: ignore [missing-attribute]
            self.db["user_playlists"].delete(playlist_id)
        return True

    def rename_playlist_by_id(self, discord_id: str, playlist_id: int, new_name: str) -> str | None:
        """Rename an owned playlist by id. Returns an error string, or None on success."""
        pl = self.get_playlist_by_id(playlist_id)
        if not pl or str(pl["discord_id"]) != str(discord_id):
            return "Playlist not found."
        normalized_new = new_name.strip().lower()
        if not normalized_new:
            return "Playlist name cannot be empty."
        if normalized_new == pl["name"]:
            return None
        try:
            with self.db.conn:
                self.db.execute(
                    "UPDATE user_playlists SET name = ? WHERE id = ?",
                    [normalized_new, playlist_id],
                )
        except Exception:  # noqa: BLE001 - UNIQUE violation = name already exists
            return f"Playlist '{normalized_new}' already exists."
        return None

    def add_song_to_playlist(self, playlist_id: int, song_query: str, song_title: str) -> int | None:
        """Add a song to a playlist. Position is auto-assigned."""
        # Get next position
        existing = list(self.db["playlist_songs"].rows_where(
            "playlist_id = ?", [playlist_id], order_by="position desc", limit=1
        ))
        next_pos = (existing[0]["position"] + 1) if existing else 1

        row = {
            "playlist_id": playlist_id,
            "song_query": song_query,
            "song_title": song_title,
            "position": next_pos,
            "added_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            # pyrefly: ignore [missing-attribute]
            return self.db["playlist_songs"].insert(row).last_pk
        except Exception:
            return None

    def remove_song_from_playlist(self, playlist_id: int, song_title: str) -> bool:
        """Remove a song from a playlist by title."""
        rows = list(self.db["playlist_songs"].rows_where(
            "playlist_id = ? AND song_title = ?", [playlist_id, song_title]
        ))
        if not rows:
            return False
        # pyrefly: ignore [missing-attribute]
        self.db["playlist_songs"].delete(rows[0]["id"])
        return True

    def get_playlist_songs(self, playlist_id: int) -> list[dict]:
        """Get all songs in a playlist, ordered by position."""
        return list(self.db["playlist_songs"].rows_where(
            "playlist_id = ?", [playlist_id], order_by="position asc"
        ))

    def rename_playlist(self, discord_id: str, old_name: str, new_name: str) -> str | None:
        """Rename one of the user's playlists. Returns an error string, or None on success."""
        normalized_old = old_name.strip().lower()
        normalized_new = new_name.strip().lower()
        rows = list(self.db["user_playlists"].rows_where(
            "discord_id = ? AND name = ?", [str(discord_id), normalized_old]
        ))
        if not rows:
            return f"Playlist '{old_name}' not found."
        if normalized_new == normalized_old:
            return None
        # pyrefly: ignore [missing-attribute]
        try:
            with self.db.conn:
                self.db.execute(
                    "UPDATE user_playlists SET name = ? WHERE id = ?",
                    [normalized_new, rows[0]["id"]],
                )
        except Exception:  # noqa: BLE001 - UNIQUE violation = name already exists
            return f"Playlist '{normalized_new}' already exists."
        return None

    def clear_playlist_songs(self, playlist_id: int) -> int:
        """Remove all songs from a playlist. Returns the number removed."""
        rows = list(self.db["playlist_songs"].rows_where(
            "playlist_id = ?", [playlist_id]
        ))
        if not rows:
            return 0
        with self.db.conn:
            self.db.execute(
                "DELETE FROM playlist_songs WHERE playlist_id = ?", [playlist_id]
            )
        return len(rows)

    def remove_playlist_songs(self, playlist_id: int, song_ids: list[int]) -> int:
        """Remove songs by row id, then renumber positions. Returns the count removed."""
        if not song_ids:
            return 0
        placeholders = ",".join("?" for _ in song_ids)
        with self.db.conn:
            cur = self.db.execute(
                f"DELETE FROM playlist_songs WHERE playlist_id = ? AND id IN ({placeholders})",
                [playlist_id, *song_ids],
            )
            removed = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            if removed:
                self._renumber_playlist_positions(playlist_id)
        return removed

    def reorder_playlist_song(self, playlist_id: int, song_id: int, direction: str) -> bool:
        """Swap one song one slot up/down in the playlist. Returns True on success."""
        songs = self.get_playlist_songs(playlist_id)
        idx = next((i for i, s in enumerate(songs) if s["id"] == song_id), None)
        if idx is None:
            return False
        if direction == "up" and idx == 0:
            return False
        if direction == "down" and idx == len(songs) - 1:
            return False
        swap_idx = idx - 1 if direction == "up" else idx + 1
        a, b = songs[idx], songs[swap_idx]
        with self.db.conn:
            self.db.execute(
                "UPDATE playlist_songs SET position = ? WHERE id = ?",
                [b["position"], a["id"]],
            )
            self.db.execute(
                "UPDATE playlist_songs SET position = ? WHERE id = ?",
                [a["position"], b["id"]],
            )
        return True

    def _renumber_playlist_positions(self, playlist_id: int) -> None:
        """Compact positions to 1..N in current order. Caller holds a with-conn txn."""
        rows = list(self.db["playlist_songs"].rows_where(
            "playlist_id = ?", [playlist_id], order_by="position asc"
        ))
        for new_pos, row in enumerate(rows, start=1):
            if row["position"] != new_pos:
                self.db.execute(
                    "UPDATE playlist_songs SET position = ? WHERE id = ?",
                    [new_pos, row["id"]],
                )

    # --- Download Cache ---

    def get_cached_song(self, video_id: str) -> dict | None:
        """Get a cached song by video_id. Updates last_used_at on hit."""
        rows = list(self.db["downloaded_songs"].rows_where(
            "video_id = ?", [video_id]
        ))
        if not rows:
            return None
        # Update last_used_at — wrap in a txn so the UPDATE commits immediately
        # (raw execute() opens a deferred txn that would otherwise sit holding
        # the write lock until some later with-conn block commits; this runs on
        # every cache hit, so it was a recurring multi-minute lock holder).
        with self.db.conn:
            self.db.execute(
                "UPDATE downloaded_songs SET last_used_at = ? WHERE video_id = ?",
                [datetime.now(timezone.utc).isoformat(), video_id],
            )
        return rows[0]

    def cache_song(self, video_id: str, title: str, duration: int, local_path: str, webpage_url: str, file_size: int) -> int | None:
        """Cache a downloaded song. Returns the row id."""
        now = datetime.now(timezone.utc).isoformat()
        row = {
            "video_id": video_id,
            "title": title,
            "duration": duration,
            "local_path": local_path,
            "webpage_url": webpage_url,
            "file_size": file_size,
            "downloaded_at": now,
            "last_used_at": now,
        }
        try:
            # pyrefly: ignore [missing-attribute]
            return self.db["downloaded_songs"].insert(row, replace=True).last_pk
        except Exception:
            return None

    def get_cache_stats(self) -> dict:
        """Get total file count and total bytes in the cache."""
        result = list(self.db.query(
            "SELECT COUNT(*) as total_files, COALESCE(SUM(file_size), 0) as total_bytes FROM downloaded_songs"
        ))
        return result[0] if result else {"total_files": 0, "total_bytes": 0}

    def get_oldest_cached_songs(self, limit: int = 10) -> list[dict]:
        """Get the least recently used cached songs."""
        return list(self.db["downloaded_songs"].rows_where(
            order_by="last_used_at asc", limit=limit
        ))

    def delete_cached_song(self, video_id: str) -> bool:
        """Delete a cached song entry by video_id."""
        rows = list(self.db["downloaded_songs"].rows_where(
            "video_id = ?", [video_id]
        ))
        if not rows:
            return False
        # pyrefly: ignore [missing-attribute]
        self.db["downloaded_songs"].delete(rows[0]["id"])
        return True

    # --- Proactive Song Offers & Requester Habits ---

    def get_requester_habits(
        self,
        days: int = 30,
        window_days: int = 14,
        now: datetime | None = None,
    ) -> list[dict]:
        """Aggregate song request habits per requester over the lookback window.

        Groups case-insensitively on requester_name, excludes automated DJ Annie
        entries, and returns each player's counts, latest timestamp, and top 10
        requested titles.
        """
        ref_now = now or datetime.now(timezone.utc)
        lookback_days = max(days, window_days)
        lookback_cutoff = (ref_now - timedelta(days=lookback_days)).isoformat()
        days_cutoff = (ref_now - timedelta(days=days)).isoformat()
        window_cutoff = (ref_now - timedelta(days=window_days)).isoformat()
        seven_day_cutoff = (ref_now - timedelta(days=7)).isoformat()

        rows = list(
            self.db.query(
                """
                SELECT requester_name, song_title, song_url, requested_at
                FROM song_requests
                WHERE requested_at >= ?
                  AND requester_name IS NOT NULL
                  AND TRIM(requester_name) != ''
                  AND LOWER(TRIM(requester_name)) != 'dj annie'
                ORDER BY requested_at DESC
                """,
                [lookback_cutoff],
            )
        )

        by_player: dict[str, dict] = {}
        for row in rows:
            raw_name = (row["requester_name"] or "").strip()
            if not raw_name:
                continue
            key = raw_name.lower()
            ts = row["requested_at"] or ""
            entry = by_player.get(key)
            if entry is None:
                entry = {
                    "requester_name": raw_name,
                    "request_count": 0,
                    "count_window": 0,
                    "count_7d": 0,
                    "last_requested_at": ts,
                    "_titles": {},
                }
                by_player[key] = entry
            if ts >= days_cutoff:
                entry["request_count"] += 1
            if ts >= window_cutoff:
                entry["count_window"] += 1
            if ts >= seven_day_cutoff:
                entry["count_7d"] += 1
            if ts > entry["last_requested_at"]:
                entry["last_requested_at"] = ts

            title = (row["song_title"] or "").strip()
            if title:
                tkey = " ".join(title.lower().split())
                tentry = entry["_titles"].get(tkey)
                if tentry is None:
                    entry["_titles"][tkey] = {
                        "song_title": title,
                        "song_url": row["song_url"],
                        "count": 1,
                        "_latest": ts,
                    }
                else:
                    tentry["count"] += 1
                    if ts > tentry["_latest"]:
                        tentry["_latest"] = ts

        habits: list[dict] = []
        for entry in by_player.values():
            titles_sorted = sorted(
                entry.pop("_titles").values(),
                key=lambda t: t["song_title"].lower(),
            )
            titles_sorted.sort(key=lambda t: t["_latest"], reverse=True)
            titles_sorted.sort(key=lambda t: t["count"], reverse=True)
            entry["top_titles"] = [
                {
                    "song_title": t["song_title"],
                    "song_url": t["song_url"],
                    "count": t["count"],
                }
                for t in titles_sorted[:10]
            ]
            habits.append(entry)

        habits.sort(
            key=lambda h: (
                -h["count_window"],
                -h["request_count"],
                h["requester_name"].lower(),
            )
        )
        return habits

    def get_recent_played_titles(
        self, hours: int = 6, now: datetime | None = None
    ) -> list[str]:
        """Return distinct song titles requested or played in the last N hours."""
        ref_now = now or datetime.now(timezone.utc)
        cutoff = (ref_now - timedelta(hours=hours)).isoformat()
        rows = list(
            self.db.query(
                """
                SELECT DISTINCT TRIM(song_title) AS song_title
                FROM song_requests
                WHERE requested_at >= ?
                  AND song_title IS NOT NULL
                  AND TRIM(song_title) != ''
                UNION
                SELECT DISTINCT TRIM(song_title) AS song_title
                FROM song_plays
                WHERE played_at >= ?
                  AND song_title IS NOT NULL
                  AND TRIM(song_title) != ''
                """,
                [cutoff, cutoff],
            )
        )
        return [r["song_title"] for r in rows if r.get("song_title")]

    def add_pending_offer(
        self,
        player_name: str,
        songs: list[str],
        ttl_minutes: int = 10,
        now: datetime | None = None,
    ) -> int | None:
        """Persist a proactive song offer for a player."""
        ref_now = now or datetime.now(timezone.utc)
        row = {
            "player_name": player_name.strip(),
            "songs_json": json.dumps(list(songs)),
            "created_at": ref_now.isoformat(),
            "expires_at": (ref_now + timedelta(minutes=ttl_minutes)).isoformat(),
            "status": "pending",
        }
        try:
            # pyrefly: ignore [missing-attribute]
            return self.db["pending_offers"].insert(row).last_pk
        except Exception:
            return None

    def get_pending_offer(
        self, player_name: str, now: datetime | None = None
    ) -> dict | None:
        """Return the latest unexpired pending offer for player_name, or None."""
        ref_now = (now or datetime.now(timezone.utc)).isoformat()
        rows = list(
            self.db.query(
                """
                SELECT id, player_name, songs_json, created_at, expires_at, status
                FROM pending_offers
                WHERE LOWER(TRIM(player_name)) = LOWER(TRIM(?))
                  AND status = 'pending'
                  AND expires_at > ?
                ORDER BY created_at DESC, id DESC
                LIMIT 1
                """,
                [player_name, ref_now],
            )
        )
        if not rows:
            return None
        row = dict(rows[0])
        try:
            row["songs"] = json.loads(row["songs_json"])
        except Exception:
            row["songs"] = []
        return row

    def set_offer_status(self, offer_id: int, status: str) -> bool:
        """Update the status of a pending_offers row inside a transaction."""
        with self.db.conn:
            cur = self.db.execute(
                "UPDATE pending_offers SET status = ? WHERE id = ?",
                [status, offer_id],
            )
        return bool(cur.rowcount and cur.rowcount > 0)

    def count_offers_since(
        self, hours: float = 1, now: datetime | None = None
    ) -> int:
        """Count total offers created in the last N hours across all players."""
        ref_now = now or datetime.now(timezone.utc)
        cutoff = (ref_now - timedelta(hours=hours)).isoformat()
        rows = list(
            self.db.query(
                "SELECT COUNT(*) AS cnt FROM pending_offers WHERE created_at >= ?",
                [cutoff],
            )
        )
        return int(rows[0]["cnt"]) if rows else 0

    def has_recent_offer_for_player(
        self, player_name: str, hours: float = 24, now: datetime | None = None
    ) -> bool:
        """Return True if an offer was created for player_name within the last N hours."""
        ref_now = now or datetime.now(timezone.utc)
        cutoff = (ref_now - timedelta(hours=hours)).isoformat()
        rows = list(
            self.db.query(
                """
                SELECT 1
                FROM pending_offers
                WHERE LOWER(TRIM(player_name)) = LOWER(TRIM(?))
                  AND created_at >= ?
                LIMIT 1
                """,
                [player_name, cutoff],
            )
        )
        return bool(rows)
