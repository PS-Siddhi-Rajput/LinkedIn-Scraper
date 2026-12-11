"""Persistent SQLite state store for cross-run profile deduplication and pagination."""

import hashlib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

from .models import CandidateProfile


def normalize_profile_url(url: str) -> str:
    """
    Canonicalize a LinkedIn profile URL for consistent deduplication.

    Strips query strings, fragments, and trailing slashes, and normalizes
    to ``https://www.linkedin.com/in/<slug>``.
    """
    raw = (url or "").strip()
    if not raw:
        return ""
    if raw.startswith("/"):
        raw = f"https://www.linkedin.com{raw}"
    elif not raw.startswith(("http://", "https://")):
        raw = f"https://{raw}"

    parsed = urlparse(raw)
    path = parsed.path.rstrip("/")
    if "/in/" in path.lower():
        idx = path.lower().index("/in/")
        slug = path[idx + 4 :].split("/")[0].strip().lower()
        if slug:
            return f"https://www.linkedin.com/in/{slug}"
    return f"https://www.linkedin.com{path.lower()}"


def _cursor_key(query_text: str) -> str:
    normalized = " ".join(query_text.strip().lower().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class StateStore:
    """Tracks seen LinkedIn profiles and search pagination cursors across runs."""

    def __init__(self, db_path: str | Path = "sourcing_state.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn: sqlite3.Connection = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._closed = False
        self._init_schema()

    def __enter__(self) -> "StateStore":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        if not self._closed:
            self._conn.close()
            self._closed = True

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS seen_profiles (
                    url TEXT PRIMARY KEY,
                    first_seen_at TEXT NOT NULL,
                    last_scraped_at TEXT,
                    role_tag TEXT,
                    status TEXT NOT NULL,
                    profile_json TEXT
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS search_cursors (
                    cursor_key TEXT PRIMARY KEY,
                    query_text TEXT NOT NULL,
                    next_page INTEGER NOT NULL DEFAULT 1,
                    exhausted INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                )
                """
            )

    def is_seen(self, url: str) -> bool:
        """Return True if this profile URL has already been recorded."""
        canonical = normalize_profile_url(url)
        if not canonical:
            return False
        row = self._conn.execute(
            "SELECT 1 FROM seen_profiles WHERE url = ? LIMIT 1",
            (canonical,),
        ).fetchone()
        return row is not None

    def filter_unseen(self, urls: Iterable[str]) -> List[str]:
        """Return deduplicated canonical URLs not yet present in seen_profiles."""
        candidates: List[str] = []
        seen_in_batch = set()
        for url in urls:
            canonical = normalize_profile_url(url)
            if canonical and canonical not in seen_in_batch:
                seen_in_batch.add(canonical)
                candidates.append(canonical)

        if not candidates:
            return []

        placeholders = ",".join("?" for _ in candidates)
        rows = self._conn.execute(
            f"SELECT url FROM seen_profiles WHERE url IN ({placeholders})",
            candidates,
        ).fetchall()
        already_seen = {row["url"] for row in rows}
        return [u for u in candidates if u not in already_seen]

    def mark_scraped(
        self,
        profile: CandidateProfile,
        role_tag: Optional[str] = None,
    ) -> None:
        """Persist a successfully scraped profile so future runs skip it."""
        canonical = normalize_profile_url(profile.linkedin_url)
        if not canonical:
            return
        now = _utc_now_iso()
        profile_json = profile.model_dump_json()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO seen_profiles (url, first_seen_at, last_scraped_at, role_tag, status, profile_json)
                VALUES (?, ?, ?, ?, 'scraped', ?)
                ON CONFLICT(url) DO UPDATE SET
                    last_scraped_at = excluded.last_scraped_at,
                    role_tag = COALESCE(excluded.role_tag, seen_profiles.role_tag),
                    status = 'scraped',
                    profile_json = excluded.profile_json
                """,
                (canonical, now, now, role_tag, profile_json),
            )

    def mark_failed(self, url: str, role_tag: Optional[str] = None) -> None:
        """Record a failed profile URL so repeated batch runs don't stall on it."""
        canonical = normalize_profile_url(url)
        if not canonical:
            return
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO seen_profiles (url, first_seen_at, last_scraped_at, role_tag, status, profile_json)
                VALUES (?, ?, ?, ?, 'failed', NULL)
                ON CONFLICT(url) DO UPDATE SET
                    last_scraped_at = excluded.last_scraped_at,
                    status = 'failed'
                """,
                (canonical, now, now, role_tag),
            )

    def get_cursor(self, query_text: str) -> Tuple[int, bool]:
        """Return ``(next_page, exhausted)`` for a search query."""
        key = _cursor_key(query_text)
        row = self._conn.execute(
            "SELECT next_page, exhausted FROM search_cursors WHERE cursor_key = ?",
            (key,),
        ).fetchone()
        if row is None:
            return 1, False
        return int(row["next_page"]), bool(row["exhausted"])

    def update_cursor(
        self,
        query_text: str,
        next_page: int,
        exhausted: bool = False,
    ) -> None:
        """Save the next unvisited page number and exhaustion flag for a query."""
        key = _cursor_key(query_text)
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO search_cursors (cursor_key, query_text, next_page, exhausted, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(cursor_key) DO UPDATE SET
                    next_page = excluded.next_page,
                    exhausted = excluded.exhausted,
                    updated_at = excluded.updated_at
                """,
                (key, query_text.strip(), next_page, int(exhausted), now),
            )

    def reset_cursors(self) -> None:
        """Reset all search page cursors back to page 1 (keeps seen_profiles intact)."""
        with self._conn:
            self._conn.execute("DELETE FROM search_cursors")

    def get_cached_profiles(self, role_tag: Optional[str] = None) -> List[CandidateProfile]:
        """Load previously scraped profiles from local SQLite storage."""
        if role_tag:
            rows = self._conn.execute(
                "SELECT profile_json FROM seen_profiles WHERE status = 'scraped' AND role_tag = ? AND profile_json IS NOT NULL",
                (role_tag,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT profile_json FROM seen_profiles WHERE status = 'scraped' AND profile_json IS NOT NULL"
            ).fetchall()
        return [CandidateProfile.model_validate_json(row["profile_json"]) for row in rows]

    def stats(self) -> Dict[str, int]:
        """Return counts of tracked profiles and search cursors."""
        total = self._conn.execute("SELECT COUNT(*) FROM seen_profiles").fetchone()[0]
        scraped = self._conn.execute(
            "SELECT COUNT(*) FROM seen_profiles WHERE status = 'scraped'"
        ).fetchone()[0]
        failed = self._conn.execute(
            "SELECT COUNT(*) FROM seen_profiles WHERE status = 'failed'"
        ).fetchone()[0]
        cursors = self._conn.execute("SELECT COUNT(*) FROM search_cursors").fetchone()[0]
        return {
            "total_seen": int(total),
            "scraped": int(scraped),
            "failed": int(failed),
            "search_cursors": int(cursors),
        }

