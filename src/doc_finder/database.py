"""SQLite + FTS5 storage and BM25 keyword search engine for Documents and Saved Links."""

from __future__ import annotations

import os
import re
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import secrets
from typing import Iterator

from doc_finder.categorizer import classify_item
from doc_finder.paths import get_default_db_path, get_default_watch_folders


DEFAULT_DB_PATH = get_default_db_path()

_QUERY_TOKEN_RE = re.compile(r'"([^"]+)"|([A-Za-z0-9_.-]+)')
_QUERY_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from",
    "in", "is", "it", "of", "on", "or", "the", "to", "with",
}


@dataclass(frozen=True)
class SearchResult:
    doc_id: int
    path: Path
    filename: str
    ext: str
    category: str
    size_bytes: int
    mtime_ns: int
    page_count: int | None
    description: str
    keywords: str
    user_notes: str
    preview_text: str
    snippet: str
    score: float
    is_link: bool = False
    url: str = ""
    author: str = ""
    topic_category: str = ""
    subcategory: str = ""
    is_phone: bool = False
    source_device: str = ""


def _build_fts_queries(raw_query: str) -> list[str]:
    """Build primary AND prefix query and fallback OR prefix query for FTS5."""
    raw_tokens: list[tuple[bool, str]] = []
    for phrase, word in _QUERY_TOKEN_RE.findall(raw_query.strip()):
        if phrase:
            escaped = phrase.replace('"', '""')
            raw_tokens.append((True, f'"{escaped}"'))
        elif word:
            clean = word.replace('"', "")
            if clean.upper() in {"AND", "OR", "NOT"}:
                continue
            raw_tokens.append((False, clean))

    if not raw_tokens:
        return []

    # Drop short English stopwords when at least one substantive token exists
    substantive = [t for t in raw_tokens if t[0] or (t[1].lower() not in _QUERY_STOPWORDS and len(t[1]) >= 2)]
    chosen = substantive if substantive else raw_tokens

    parts: list[str] = []
    for is_phrase, val in chosen:
        if is_phrase:
            parts.append(val)
        elif len(val) >= 3:
            parts.append(f'"{val}"*')
        else:
            parts.append(f'"{val}"')

    if len(parts) == 1:
        return [parts[0]]
    return [" ".join(parts), " OR ".join(parts)]


class DocumentDatabase:
    def __init__(self, db_path: Path = DEFAULT_DB_PATH) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    path TEXT NOT NULL UNIQUE,
                    filename TEXT NOT NULL,
                    ext TEXT NOT NULL,
                    category TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    page_count INTEGER,
                    description TEXT NOT NULL,
                    keywords TEXT NOT NULL,
                    user_notes TEXT NOT NULL DEFAULT '',
                    preview_text TEXT NOT NULL DEFAULT '',
                    indexed_at REAL NOT NULL
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5(
                    filename,
                    description,
                    keywords,
                    user_notes,
                    content,
                    tokenize='porter unicode61'
                );

                CREATE TABLE IF NOT EXISTS saved_links (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    url TEXT NOT NULL UNIQUE,
                    platform TEXT NOT NULL,
                    title TEXT NOT NULL,
                    author TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL,
                    keywords TEXT NOT NULL,
                    user_notes TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS links_fts USING fts5(
                    title,
                    platform,
                    author,
                    description,
                    keywords,
                    user_notes,
                    content,
                    tokenize='porter unicode61'
                );

                CREATE TABLE IF NOT EXISTS watch_folders (
                    path TEXT PRIMARY KEY,
                    added_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    login_id TEXT NOT NULL UNIQUE,
                    display_name TEXT NOT NULL DEFAULT '',
                    salt_b64 TEXT NOT NULL,
                    password_hash_b64 TEXT NOT NULL,
                    recovery_salt_b64 TEXT NOT NULL,
                    recovery_hash_b64 TEXT NOT NULL,
                    iterations INTEGER NOT NULL DEFAULT 200000,
                    credential_version INTEGER NOT NULL DEFAULT 1,
                    created_utc TEXT NOT NULL,
                    updated_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS mobile_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id TEXT NOT NULL,
                    device_name TEXT NOT NULL DEFAULT 'Phone',
                    remote_path TEXT NOT NULL,
                    relative_path TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    ext TEXT NOT NULL,
                    category TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    mtime_ms INTEGER NOT NULL DEFAULT 0,
                    description TEXT NOT NULL DEFAULT '',
                    keywords TEXT NOT NULL DEFAULT '',
                    preview_text TEXT NOT NULL DEFAULT '',
                    synced_at REAL NOT NULL,
                    UNIQUE(device_id, remote_path)
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS mobile_items_fts USING fts5(
                    filename,
                    relative_path,
                    category,
                    description,
                    keywords,
                    preview_text,
                    tokenize='porter unicode61'
                );
                """
            )
            existing = conn.execute("SELECT COUNT(*) FROM watch_folders").fetchone()[0]
            if existing == 0:
                now = time.time()
                for folder in get_default_watch_folders():
                    conn.execute(
                        "INSERT OR IGNORE INTO watch_folders(path, added_at) VALUES (?, ?)",
                        (folder, now),
                    )
            self._ensure_column(conn, "documents", "topic_category", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "documents", "subcategory", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "documents", "category_manual", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "saved_links", "topic_category", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "saved_links", "subcategory", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "saved_links", "category_manual", "INTEGER NOT NULL DEFAULT 0")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_docs_topic_cat ON documents(topic_category, subcategory)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_links_topic_cat ON saved_links(topic_category, subcategory)")
        self.backfill_categories()

    @staticmethod
    def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        cols = {str(r["name"]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def backfill_categories(self, *, force: bool = False) -> int:
        """Populate semantic (topic_category, subcategory) for documents and saved links."""
        updated = 0
        with self._connect() as conn:
            where_doc = "WHERE d.category_manual = 0" if force else "WHERE TRIM(d.topic_category) = '' OR TRIM(d.subcategory) = ''"
            doc_rows = conn.execute(
                f"""
                SELECT d.id, d.path, d.filename, d.ext, d.description, d.keywords,
                       d.user_notes, d.preview_text, COALESCE(f.content, '') AS content
                FROM documents d
                LEFT JOIN documents_fts f ON f.rowid = d.id
                {where_doc}
                """
            ).fetchall()
            for r in doc_rows:
                tc, sc = classify_item(
                    title=r["filename"],
                    description=r["description"],
                    keywords=r["keywords"],
                    user_notes=r["user_notes"],
                    content=r["content"] or r["preview_text"],
                    path_str=r["path"],
                    ext=r["ext"],
                    is_link=False,
                )
                conn.execute(
                    "UPDATE documents SET topic_category = ?, subcategory = ? WHERE id = ?",
                    (tc, sc, r["id"]),
                )
                updated += 1

            where_link = "WHERE category_manual = 0" if force else "WHERE TRIM(topic_category) = '' OR TRIM(subcategory) = ''"
            link_rows = conn.execute(
                f"""
                SELECT id, url, platform, title, description, keywords, user_notes, content
                FROM saved_links
                {where_link}
                """
            ).fetchall()
            for r in link_rows:
                tc, sc = classify_item(
                    title=r["title"],
                    description=r["description"],
                    keywords=r["keywords"],
                    user_notes=r["user_notes"],
                    content=r["content"],
                    url=r["url"],
                    platform=r["platform"],
                    is_link=True,
                )
                conn.execute(
                    "UPDATE saved_links SET topic_category = ?, subcategory = ? WHERE id = ?",
                    (tc, sc, r["id"]),
                )
                updated += 1
        return updated

    def recategorize_all(self, *, overwrite_manual: bool = False) -> int:
        """Re-run automatic category & subcategory classification across the library."""
        if not overwrite_manual:
            return self.backfill_categories(force=True)
        with self._connect() as conn:
            conn.execute("UPDATE documents SET category_manual = 0")
            conn.execute("UPDATE saved_links SET category_manual = 0")
        return self.backfill_categories(force=True)

    def get_setting(self, key: str, default: str = "") -> str:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO app_settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def get_or_create_share_token(self) -> str:
        token = self.get_setting("share_token")
        if not token:
            token = secrets.token_urlsafe(12)
            self.set_setting("share_token", token)
        return token

    def get_watch_folders(self) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT path FROM watch_folders ORDER BY path").fetchall()
            return [r["path"] for r in rows]

    def add_watch_folder(self, folder: str) -> None:
        normalized = str(Path(folder).resolve())
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO watch_folders(path, added_at) VALUES (?, ?)",
                (normalized, time.time()),
            )

    def remove_watch_folder(self, folder: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM watch_folders WHERE path = ?", (folder,))

    def set_watch_folders(self, folders: list[str]) -> list[str]:
        """Replace watched folders/drives atomically and return normalized paths."""
        seen: set[str] = set()
        normalized: list[str] = []
        for raw in folders:
            clean = str(Path(raw).resolve())
            key = clean.lower() if os.name == "nt" else clean
            if key not in seen:
                seen.add(key)
                normalized.append(clean)
        now = time.time()
        with self._connect() as conn:
            conn.execute("DELETE FROM watch_folders")
            for folder in normalized:
                conn.execute(
                    "INSERT INTO watch_folders(path, added_at) VALUES (?, ?)",
                    (folder, now),
                )
        return normalized

    def get_indexed_signatures(self) -> dict[str, tuple[int, int, int]]:
        """Return {path: (id, size_bytes, mtime_ns)} for fast incremental diffing."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, path, size_bytes, mtime_ns FROM documents"
            ).fetchall()
            return {
                r["path"]: (r["id"], r["size_bytes"], r["mtime_ns"])
                for r in rows
            }

    def upsert_document(
        self,
        *,
        path: Path,
        size_bytes: int,
        mtime_ns: int,
        page_count: int | None,
        category: str,
        description: str,
        keywords: str,
        preview_text: str,
        content: str,
        topic_category: str | None = None,
        subcategory: str | None = None,
    ) -> None:
        path_str = str(path)
        filename = path.name
        ext = path.suffix.lower() or ""
        now = time.time()

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id, user_notes, topic_category, subcategory, category_manual FROM documents WHERE path = ?",
                (path_str,),
            ).fetchone()

            if existing and existing["category_manual"] and topic_category is None and subcategory is None:
                resolved_tc = existing["topic_category"]
                resolved_sc = existing["subcategory"]
                manual_flag = 1
            elif topic_category is not None or subcategory is not None:
                auto_tc, auto_sc = classify_item(
                    title=filename,
                    description=description,
                    keywords=keywords,
                    user_notes=(existing["user_notes"] if existing else ""),
                    content=content or preview_text,
                    path_str=path_str,
                    ext=ext,
                    is_link=False,
                )
                resolved_tc = (topic_category or auto_tc).strip()
                resolved_sc = (subcategory or auto_sc).strip()
                manual_flag = 1
            else:
                resolved_tc, resolved_sc = classify_item(
                    title=filename,
                    description=description,
                    keywords=keywords,
                    user_notes=(existing["user_notes"] if existing else ""),
                    content=content or preview_text,
                    path_str=path_str,
                    ext=ext,
                    is_link=False,
                )
                manual_flag = 0

            if existing:
                doc_id = existing["id"]
                user_notes = existing["user_notes"]
                conn.execute(
                    """
                    UPDATE documents
                    SET filename = ?, ext = ?, category = ?, topic_category = ?,
                        subcategory = ?, category_manual = ?, size_bytes = ?,
                        mtime_ns = ?, page_count = ?, description = ?,
                        keywords = ?, preview_text = ?, indexed_at = ?
                    WHERE id = ?
                    """,
                    (
                        filename, ext, category, resolved_tc, resolved_sc, manual_flag,
                        size_bytes, mtime_ns, page_count, description, keywords,
                        preview_text, now, doc_id,
                    ),
                )
                conn.execute("DELETE FROM documents_fts WHERE rowid = ?", (doc_id,))
            else:
                user_notes = ""
                cur = conn.execute(
                    """
                    INSERT INTO documents (
                        path, filename, ext, category, topic_category, subcategory,
                        category_manual, size_bytes, mtime_ns, page_count,
                        description, keywords, user_notes, preview_text, indexed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?)
                    """,
                    (
                        path_str, filename, ext, category, resolved_tc, resolved_sc,
                        manual_flag, size_bytes, mtime_ns, page_count, description,
                        keywords, preview_text, now,
                    ),
                )
                doc_id = int(cur.lastrowid)

            conn.execute(
                """
                INSERT INTO documents_fts (rowid, filename, description, keywords, user_notes, content)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (doc_id, filename, description, keywords, user_notes, content),
            )

    def upsert_link(
        self,
        *,
        url: str,
        platform: str,
        title: str,
        author: str,
        description: str,
        keywords: str,
        content: str,
        user_notes: str = "",
        topic_category: str | None = None,
        subcategory: str | None = None,
    ) -> int:
        now = time.time()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id, user_notes, topic_category, subcategory, category_manual FROM saved_links WHERE url = ?",
                (url,),
            ).fetchone()
            merged_notes = (user_notes.strip() or existing["user_notes"]) if existing else user_notes.strip()

            if existing and existing["category_manual"] and topic_category is None and subcategory is None:
                resolved_tc = existing["topic_category"]
                resolved_sc = existing["subcategory"]
                manual_flag = 1
            elif topic_category is not None or subcategory is not None:
                auto_tc, auto_sc = classify_item(
                    title=title,
                    description=description,
                    keywords=keywords,
                    user_notes=merged_notes,
                    content=content,
                    url=url,
                    platform=platform,
                    is_link=True,
                )
                resolved_tc = (topic_category or auto_tc).strip()
                resolved_sc = (subcategory or auto_sc).strip()
                manual_flag = 1
            else:
                resolved_tc, resolved_sc = classify_item(
                    title=title,
                    description=description,
                    keywords=keywords,
                    user_notes=merged_notes,
                    content=content,
                    url=url,
                    platform=platform,
                    is_link=True,
                )
                manual_flag = 0

            if existing:
                link_id = int(existing["id"])
                conn.execute(
                    """
                    UPDATE saved_links
                    SET platform = ?, title = ?, author = ?, description = ?,
                        keywords = ?, user_notes = ?, content = ?,
                        topic_category = ?, subcategory = ?, category_manual = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        platform, title, author, description, keywords, merged_notes,
                        content, resolved_tc, resolved_sc, manual_flag, now, link_id,
                    ),
                )
                conn.execute("DELETE FROM links_fts WHERE rowid = ?", (link_id,))
            else:
                cur = conn.execute(
                    """
                    INSERT INTO saved_links (
                        url, platform, title, author, description, keywords,
                        user_notes, content, topic_category, subcategory,
                        category_manual, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        url, platform, title, author, description, keywords,
                        merged_notes, content, resolved_tc, resolved_sc,
                        manual_flag, now, now,
                    ),
                )
                link_id = int(cur.lastrowid)

            conn.execute(
                """
                INSERT INTO links_fts (rowid, title, platform, author, description, keywords, user_notes, content)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (link_id, title, platform, author, description, keywords, merged_notes, content),
            )
            return link_id

    def delete_link(self, link_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM links_fts WHERE rowid = ?", (link_id,))
            conn.execute("DELETE FROM saved_links WHERE id = ?", (link_id,))

    def list_incomplete_links(self, limit: int = 300) -> list[dict[str, str | int]]:
        """Return saved links missing extracted titles, summaries, or [Meta] engagement blocks."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, url, platform, title, author, description, keywords, user_notes, content
                FROM saved_links
                WHERE LOWER(TRIM(title)) IN ('', 'instagram', 'instagram saved item', 'threads', 'linkedin', 'web saved item')
                   OR description LIKE '%click Edit%'
                   OR description LIKE '%no extractable text%'
                   OR COALESCE(content, '') NOT LIKE '[Meta]%'
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_document(self, doc_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM documents_fts WHERE rowid = ?", (doc_id,))
            conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))

    def delete_paths(self, paths: list[str]) -> None:
        if not paths:
            return
        with self._connect() as conn:
            for path_str in paths:
                row = conn.execute(
                    "SELECT id FROM documents WHERE path = ?", (path_str,)
                ).fetchone()
                if row:
                    conn.execute("DELETE FROM documents_fts WHERE rowid = ?", (row["id"],))
                    conn.execute("DELETE FROM documents WHERE id = ?", (row["id"],))

    def update_user_notes(self, doc_id: int, user_notes: str, *, is_link: bool = False) -> None:
        with self._connect() as conn:
            if is_link:
                row = conn.execute(
                    "SELECT title, platform, author, description, keywords, content FROM saved_links WHERE id = ?",
                    (doc_id,),
                ).fetchone()
                if not row:
                    return
                self.update_item_details(
                    doc_id,
                    is_link=True,
                    title=row["title"],
                    author=row["author"],
                    description=row["description"],
                    keywords=row["keywords"],
                    user_notes=user_notes,
                )
                return

            row = conn.execute(
                "SELECT filename, description, keywords FROM documents WHERE id = ?",
                (doc_id,),
            ).fetchone()
            if not row:
                return
            self.update_item_details(
                doc_id,
                is_link=False,
                title=row["filename"],
                author="",
                description=row["description"],
                keywords=row["keywords"],
                user_notes=user_notes,
            )

    def update_item_details(
        self,
        doc_id: int,
        *,
        is_link: bool,
        title: str,
        author: str,
        description: str,
        keywords: str,
        user_notes: str,
        content: str | None = None,
        topic_category: str | None = None,
        subcategory: str | None = None,
    ) -> None:
        """Persist edited summary, title, author, keywords, notes, category, and optional content into SQLite + FTS5."""
        with self._connect() as conn:
            if is_link:
                row = conn.execute(
                    "SELECT url, platform, content, topic_category, subcategory, category_manual FROM saved_links WHERE id = ?",
                    (doc_id,),
                ).fetchone()
                if not row:
                    return
                clean_title = title.strip() or "Saved Link"
                clean_author = author.strip()
                clean_desc = description.strip()
                clean_kw = keywords.strip()
                clean_notes = user_notes.strip()
                clean_content = row["content"] if content is None else content.strip()
                if topic_category is not None or subcategory is not None:
                    new_tc = (topic_category if topic_category is not None else row["topic_category"]).strip()
                    new_sc = (subcategory if subcategory is not None else row["subcategory"]).strip()
                    manual_flag = 1
                elif not row["category_manual"]:
                    new_tc, new_sc = classify_item(
                        title=clean_title,
                        description=clean_desc,
                        keywords=clean_kw,
                        user_notes=clean_notes,
                        content=clean_content,
                        url=row["url"],
                        platform=row["platform"],
                        is_link=True,
                    )
                    manual_flag = 0
                else:
                    new_tc, new_sc, manual_flag = row["topic_category"], row["subcategory"], 1
                conn.execute(
                    """
                    UPDATE saved_links
                    SET title = ?, author = ?, description = ?, keywords = ?,
                        user_notes = ?, content = ?, topic_category = ?, subcategory = ?,
                        category_manual = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        clean_title,
                        clean_author,
                        clean_desc,
                        clean_kw,
                        clean_notes,
                        clean_content,
                        new_tc,
                        new_sc,
                        manual_flag,
                        time.time(),
                        doc_id,
                    ),
                )
                conn.execute("DELETE FROM links_fts WHERE rowid = ?", (doc_id,))
                conn.execute(
                    """
                    INSERT INTO links_fts (rowid, title, platform, author, description, keywords, user_notes, content)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        doc_id, clean_title, row["platform"], clean_author,
                        clean_desc, clean_kw, clean_notes, clean_content,
                    ),
                )
                return

            row = conn.execute(
                "SELECT path, filename, ext, topic_category, subcategory, category_manual FROM documents WHERE id = ?",
                (doc_id,),
            ).fetchone()
            if not row:
                return
            fts_row = conn.execute(
                "SELECT content FROM documents_fts WHERE rowid = ?", (doc_id,)
            ).fetchone()
            existing_content = fts_row["content"] if fts_row else ""
            clean_desc = description.strip()
            clean_kw = keywords.strip()
            clean_notes = user_notes.strip()
            new_content = existing_content if content is None else content.strip()
            if topic_category is not None or subcategory is not None:
                new_tc = (topic_category if topic_category is not None else row["topic_category"]).strip()
                new_sc = (subcategory if subcategory is not None else row["subcategory"]).strip()
                manual_flag = 1
            elif not row["category_manual"]:
                new_tc, new_sc = classify_item(
                    title=row["filename"],
                    description=clean_desc,
                    keywords=clean_kw,
                    user_notes=clean_notes,
                    content=new_content,
                    path_str=row["path"],
                    ext=row["ext"],
                    is_link=False,
                )
                manual_flag = 0
            else:
                new_tc, new_sc, manual_flag = row["topic_category"], row["subcategory"], 1

            if content is None:
                conn.execute(
                    """
                    UPDATE documents
                    SET description = ?, keywords = ?, user_notes = ?,
                        topic_category = ?, subcategory = ?, category_manual = ?
                    WHERE id = ?
                    """,
                    (clean_desc, clean_kw, clean_notes, new_tc, new_sc, manual_flag, doc_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE documents
                    SET description = ?, keywords = ?, user_notes = ?, preview_text = ?,
                        topic_category = ?, subcategory = ?, category_manual = ?
                    WHERE id = ?
                    """,
                    (clean_desc, clean_kw, clean_notes, new_content[:4000], new_tc, new_sc, manual_flag, doc_id),
                )
            conn.execute("DELETE FROM documents_fts WHERE rowid = ?", (doc_id,))
            conn.execute(
                """
                INSERT INTO documents_fts (rowid, filename, description, keywords, user_notes, content)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (doc_id, row["filename"], clean_desc, clean_kw, clean_notes, new_content),
            )

    def get_stats(self) -> tuple[int, int, list[str]]:
        with self._connect() as conn:
            doc_count = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
            link_count = conn.execute("SELECT COUNT(*) FROM saved_links").fetchone()[0]
            doc_cats = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT topic_category FROM documents WHERE TRIM(topic_category) != ''"
                ).fetchall()
            ]
            link_cats = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT topic_category FROM saved_links WHERE TRIM(topic_category) != ''"
                ).fetchall()
            ]
            combined = sorted(set(doc_cats) | set(link_cats))
            return int(doc_count), int(link_count), combined

    def get_subcategories(self, topic_category: str = "All") -> list[str]:
        with self._connect() as conn:
            if topic_category and topic_category != "All":
                d = [
                    r[0]
                    for r in conn.execute(
                        "SELECT DISTINCT subcategory FROM documents WHERE topic_category = ? AND TRIM(subcategory) != ''",
                        (topic_category,),
                    ).fetchall()
                ]
                l = [
                    r[0]
                    for r in conn.execute(
                        "SELECT DISTINCT subcategory FROM saved_links WHERE topic_category = ? AND TRIM(subcategory) != ''",
                        (topic_category,),
                    ).fetchall()
                ]
            else:
                d = [
                    r[0]
                    for r in conn.execute(
                        "SELECT DISTINCT subcategory FROM documents WHERE TRIM(subcategory) != ''"
                    ).fetchall()
                ]
                l = [
                    r[0]
                    for r in conn.execute(
                        "SELECT DISTINCT subcategory FROM saved_links WHERE TRIM(subcategory) != ''"
                    ).fetchall()
                ]
            return sorted(set(d) | set(l))

    def get_category_dashboard(
        self,
        *,
        item_type: str = "All",
        filter_text: str = "",
    ) -> dict:
        """Aggregate all documents and links into Categories & Subcategories for the Dashboard."""
        needle = filter_text.strip().lower()
        buckets: dict[str, dict] = {}
        total_docs = 0
        total_links = 0
        total_needs_note = 0

        def _ensure(cat_name: str, sub_name: str) -> dict:
            c = buckets.setdefault(
                cat_name,
                {"category": cat_name, "docs": 0, "links": 0, "total": 0, "needs_note": 0, "_subs": {}},
            )
            s = c["_subs"].setdefault(
                sub_name,
                {"subcategory": sub_name, "docs": 0, "links": 0, "total": 0, "needs_note": 0},
            )
            return c, s

        with self._connect() as conn:
            if item_type in {"All", "PDFs & Docs"}:
                rows = conn.execute(
                    """
                    SELECT topic_category, subcategory,
                           COUNT(*) AS cnt,
                           SUM(CASE WHEN user_notes IS NULL OR TRIM(user_notes) = '' THEN 1 ELSE 0 END) AS nn
                    FROM documents
                    GROUP BY topic_category, subcategory
                    """
                ).fetchall()
                for r in rows:
                    cat_name = (r["topic_category"] or "General Documents").strip()
                    sub_name = (r["subcategory"] or "Notes & Files").strip()
                    if needle and needle not in cat_name.lower() and needle not in sub_name.lower():
                        continue
                    cnt = int(r["cnt"] or 0)
                    nn = int(r["nn"] or 0)
                    c, s = _ensure(cat_name, sub_name)
                    c["docs"] += cnt
                    c["total"] += cnt
                    c["needs_note"] += nn
                    s["docs"] += cnt
                    s["total"] += cnt
                    s["needs_note"] += nn
                    total_docs += cnt
                    total_needs_note += nn

            if item_type in {"All", "Links & Media"}:
                rows = conn.execute(
                    """
                    SELECT topic_category, subcategory,
                           COUNT(*) AS cnt,
                           SUM(CASE WHEN user_notes IS NULL OR TRIM(user_notes) = '' THEN 1 ELSE 0 END) AS nn
                    FROM saved_links
                    GROUP BY topic_category, subcategory
                    """
                ).fetchall()
                for r in rows:
                    cat_name = (r["topic_category"] or "Saved Media").strip()
                    sub_name = (r["subcategory"] or "Web Bookmarks").strip()
                    if needle and needle not in cat_name.lower() and needle not in sub_name.lower():
                        continue
                    cnt = int(r["cnt"] or 0)
                    nn = int(r["nn"] or 0)
                    c, s = _ensure(cat_name, sub_name)
                    c["links"] += cnt
                    c["total"] += cnt
                    c["needs_note"] += nn
                    s["links"] += cnt
                    s["total"] += cnt
                    s["needs_note"] += nn
                    total_links += cnt
                    total_needs_note += nn

            # Collect recent representative titles per category and format/source mix
            samples_map: dict[str, list[tuple[float, str, str]]] = {}
            source_mix: dict[str, int] = {
                "PDF": 0,
                "Docs & Notes": 0,
                "YouTube": 0,
                "Instagram": 0,
                "LinkedIn": 0,
                "Web": 0,
            }
            if item_type in {"All", "PDFs & Docs"}:
                pdf_cnt = conn.execute("SELECT COUNT(*) FROM documents WHERE ext = '.pdf'").fetchone()[0]
                other_cnt = conn.execute("SELECT COUNT(*) FROM documents WHERE ext != '.pdf'").fetchone()[0]
                source_mix["PDF"] = int(pdf_cnt or 0)
                source_mix["Docs & Notes"] = int(other_cnt or 0)
                for r in conn.execute(
                    "SELECT topic_category, filename, ext, mtime_ns FROM documents ORDER BY mtime_ns DESC LIMIT 120"
                ).fetchall():
                    cat_name = (r["topic_category"] or "General Documents").strip()
                    if cat_name in buckets:
                        lst = samples_map.setdefault(cat_name, [])
                        if len(lst) < 3:
                            badge = (r["ext"] or "").lstrip(".").upper() or "DOC"
                            lst.append((float(r["mtime_ns"]) / 1_000_000_000.0, badge, r["filename"]))

            if item_type in {"All", "Links & Media"}:
                for pr in conn.execute("SELECT platform, COUNT(*) AS cnt FROM saved_links GROUP BY platform").fetchall():
                    plat = str(pr["platform"] or "Web")
                    if plat in source_mix:
                        source_mix[plat] += int(pr["cnt"] or 0)
                    else:
                        source_mix["Web"] += int(pr["cnt"] or 0)
                for r in conn.execute(
                    "SELECT topic_category, platform, title, url, updated_at FROM saved_links ORDER BY updated_at DESC LIMIT 120"
                ).fetchall():
                    cat_name = (r["topic_category"] or "Saved Media").strip()
                    if cat_name in buckets:
                        lst = samples_map.setdefault(cat_name, [])
                        if len(lst) < 4:
                            badge = {"YouTube": "YT", "Instagram": "IG", "LinkedIn": "LI"}.get(r["platform"], "WEB")
                            disp = r["title"] if (r["title"] and r["title"].lower() != "instagram") else r["url"]
                            lst.append((float(r["updated_at"]), badge, disp))

        categories_out: list[dict] = []
        sub_total_count = 0
        for c in buckets.values():
            subs = sorted(c.pop("_subs").values(), key=lambda x: (-x["total"], x["subcategory"].lower()))
            sub_total_count += len(subs)
            c["subcategories"] = subs
            raw_samples = sorted(samples_map.get(c["category"], []), key=lambda x: -x[0])[:2]
            c["samples"] = [{"badge": b, "title": t} for _ts, b, t in raw_samples]
            categories_out.append(c)

        categories_out.sort(key=lambda x: (-x["total"], x["category"].lower()))
        return {
            "summary": {
                "total": total_docs + total_links,
                "docs": total_docs,
                "links": total_links,
                "categories": len(categories_out),
                "subcategories": sub_total_count,
                "needs_note": total_needs_note,
            },
            "source_mix": source_mix,
            "categories": categories_out,
        }

    def search(
        self,
        query: str = "",
        *,
        ext_group: str = "All",
        category: str = "All",
        subcategory: str = "All",
        source_filter: str = "All Sources",
        limit: int = 100,
    ) -> list[SearchResult]:
        needs_note_only = source_filter == "Needs a note"
        is_platform_cat = category in {"YouTube", "Instagram", "LinkedIn", "Web"}
        include_docs = (
            source_filter in {"All Sources", "Documents", "Needs a note"}
            and not is_platform_cat
        )
        include_phone = (
            source_filter in {"All Sources", "Phone"}
            and not is_platform_cat
        )
        include_links = (
            source_filter in {"All Sources", "Needs a note", "Reels & Links", "YouTube", "Instagram", "LinkedIn", "WhatsApp"}
            and ext_group == "All"
        )

        results: list[SearchResult] = []
        if include_docs:
            results.extend(
                self._search_documents(
                    query,
                    ext_group=ext_group,
                    category=category,
                    subcategory=subcategory,
                    needs_note_only=needs_note_only,
                    limit=limit,
                )
            )
        if include_phone:
            results.extend(
                self._search_mobile_items(
                    query,
                    ext_group=ext_group,
                    category=category,
                    limit=limit,
                )
            )
        if include_links:
            link_cat_filter = "All" if is_platform_cat else category
            if source_filter == "WhatsApp":
                effective_query = f"whatsapp {query}".strip()
                results.extend(
                    self._search_links(
                        effective_query,
                        platform="All",
                        category=link_cat_filter,
                        subcategory=subcategory,
                        needs_note_only=needs_note_only,
                        limit=limit,
                    )
                )
            else:
                platform_filter = (
                    source_filter
                    if source_filter in {"YouTube", "Instagram", "LinkedIn"}
                    else (category if is_platform_cat else "All")
                )
                results.extend(
                    self._search_links(
                        query,
                        platform=platform_filter,
                        category=link_cat_filter,
                        subcategory=subcategory,
                        needs_note_only=needs_note_only,
                        limit=limit,
                    )
                )

        if query.strip():
            results.sort(key=lambda r: (r.score, -r.mtime_ns))
        else:
            results.sort(key=lambda r: -r.mtime_ns)
        return results[:limit]

    def _search_documents(
        self,
        query: str,
        *,
        ext_group: str,
        category: str,
        subcategory: str = "All",
        needs_note_only: bool = False,
        limit: int,
    ) -> list[SearchResult]:
        filters_sql, filter_params = self._build_filter_clause(
            ext_group,
            category,
            subcategory=subcategory,
            needs_note_only=needs_note_only,
        )
        fts_candidates = _build_fts_queries(query)

        with self._connect() as conn:
            if not fts_candidates:
                rows = conn.execute(
                    f"""
                    SELECT id, path, filename, ext, category, topic_category, subcategory,
                           size_bytes, mtime_ns, page_count, description, keywords,
                           user_notes, preview_text, '' AS snippet, 0.0 AS score
                    FROM documents
                    {filters_sql}
                    ORDER BY mtime_ns DESC
                    LIMIT ?
                    """,
                    (*filter_params, limit),
                ).fetchall()
                return [self._row_to_doc_result(r) for r in rows]

            for fts_query in fts_candidates:
                where_extra = f"AND {filters_sql[6:]}" if filters_sql else ""
                sql = f"""
                    SELECT d.id, d.path, d.filename, d.ext, d.category, d.topic_category,
                           d.subcategory, d.size_bytes, d.mtime_ns, d.page_count,
                           d.description, d.keywords, d.user_notes, d.preview_text,
                           '' AS snippet,
                           bm25(documents_fts, 6.0, 4.0, 4.0, 5.0, 1.0) AS score
                    FROM documents_fts
                    JOIN documents d ON d.id = documents_fts.rowid
                    WHERE documents_fts MATCH ?
                    {where_extra}
                    ORDER BY score ASC, d.mtime_ns DESC
                    LIMIT ?
                """
                try:
                    rows = conn.execute(sql, (fts_query, *filter_params, limit)).fetchall()
                except sqlite3.OperationalError:
                    rows = []
                if rows:
                    return [self._row_to_doc_result(r) for r in rows]

            # Safe LIKE fallback if user typed special symbols / unmatched FTS tokens
            like_val = f"%{query.strip()}%"
            where_extra = f"AND {filters_sql[6:]}" if filters_sql else ""
            fallback_sql = f"""
                SELECT id, path, filename, ext, category, topic_category, subcategory,
                       size_bytes, mtime_ns, page_count, description, keywords,
                       user_notes, preview_text, '' AS snippet, 0.0 AS score
                FROM documents
                WHERE (filename LIKE ? OR description LIKE ? OR keywords LIKE ? OR user_notes LIKE ?)
                {where_extra}
                ORDER BY mtime_ns DESC
                LIMIT ?
            """
            fb_rows = conn.execute(fallback_sql, (like_val, like_val, like_val, like_val, *filter_params, limit)).fetchall()
            return [self._row_to_doc_result(r) for r in fb_rows]

    def get_item_snippet(self, doc_id: int, query: str, *, is_link: bool = False) -> str:
        """Fetch highlighted FTS5 snippet for a single selected item in <5ms."""
        fts_candidates = _build_fts_queries(query)
        if not fts_candidates:
            return ""
        table = "links_fts" if is_link else "documents_fts"
        col_idx = 6 if is_link else 4
        with self._connect() as conn:
            for fts_query in fts_candidates:
                try:
                    row = conn.execute(
                        f"SELECT snippet({table}, {col_idx}, '«', '»', '…', 24) AS snip FROM {table} WHERE rowid = ? AND {table} MATCH ?",
                        (doc_id, fts_query),
                    ).fetchone()
                except sqlite3.OperationalError:
                    row = None
                if row and row["snip"]:
                    return str(row["snip"])
        return ""

    def _search_links(
        self,
        query: str,
        *,
        platform: str,
        category: str = "All",
        subcategory: str = "All",
        needs_note_only: bool = False,
        limit: int,
    ) -> list[SearchResult]:
        fts_candidates = _build_fts_queries(query)
        clauses: list[str] = []
        plat_params: list[str] = []
        if platform != "All":
            clauses.append("platform = ?")
            plat_params.append(platform)
        if category and category != "All":
            clauses.append("topic_category = ?")
            plat_params.append(category)
        if subcategory and subcategory != "All":
            clauses.append("subcategory = ?")
            plat_params.append(subcategory)
        if needs_note_only:
            clauses.append("(user_notes IS NULL OR TRIM(user_notes) = '')")
        plat_clause = ("WHERE " + " AND ".join(clauses)) if clauses else ""

        with self._connect() as conn:
            if not fts_candidates:
                rows = conn.execute(
                    f"""
                    SELECT id, url, platform, title, author, description, keywords,
                           user_notes, content, topic_category, subcategory,
                           updated_at, '' AS snippet, 0.0 AS score
                    FROM saved_links
                    {plat_clause}
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (*plat_params, limit),
                ).fetchall()
                return [self._row_to_link_result(r) for r in rows]

            for fts_query in fts_candidates:
                extra_parts: list[str] = []
                if platform != "All":
                    extra_parts.append("l.platform = ?")
                if category and category != "All":
                    extra_parts.append("l.topic_category = ?")
                if subcategory and subcategory != "All":
                    extra_parts.append("l.subcategory = ?")
                if needs_note_only:
                    extra_parts.append("(l.user_notes IS NULL OR TRIM(l.user_notes) = '')")
                extra = ("AND " + " AND ".join(extra_parts)) if extra_parts else ""
                sql = f"""
                    SELECT l.id, l.url, l.platform, l.title, l.author, l.description,
                           l.keywords, l.user_notes, l.content, l.topic_category, l.subcategory,
                           l.updated_at, '' AS snippet,
                           bm25(links_fts, 6.0, 3.0, 3.0, 4.0, 4.0, 5.0, 1.0) AS score
                    FROM links_fts
                    JOIN saved_links l ON l.id = links_fts.rowid
                    WHERE links_fts MATCH ?
                    {extra}
                    ORDER BY score ASC, l.updated_at DESC
                    LIMIT ?
                """
                try:
                    rows = conn.execute(sql, (fts_query, *plat_params, limit)).fetchall()
                except sqlite3.OperationalError:
                    rows = []
                if rows:
                    return [self._row_to_link_result(r) for r in rows]

            like_val = f"%{query.strip()}%"
            extra_like = ("AND " + " AND ".join(clauses)) if clauses else ""
            fb_sql = f"""
                SELECT id, url, platform, title, author, description, keywords,
                       user_notes, content, topic_category, subcategory,
                       updated_at, '' AS snippet, 0.0 AS score
                FROM saved_links
                WHERE (title LIKE ? OR description LIKE ? OR keywords LIKE ? OR user_notes LIKE ? OR url LIKE ?)
                {extra_like}
                ORDER BY updated_at DESC
                LIMIT ?
            """
            fb_rows = conn.execute(
                fb_sql, (like_val, like_val, like_val, like_val, like_val, *plat_params, limit)
            ).fetchall()
            return [self._row_to_link_result(r) for r in fb_rows]

    @staticmethod
    def _build_filter_clause(
        ext_group: str,
        category: str,
        *,
        subcategory: str = "All",
        needs_note_only: bool = False,
    ) -> tuple[str, list[str]]:
        clauses: list[str] = []
        params: list[str] = []

        if ext_group == "PDF":
            clauses.append("ext = '.pdf'")
        elif ext_group == "Excel":
            clauses.append("ext IN ('.xlsx', '.xlsm', '.csv')")
        elif ext_group == "Word / ePub / PPT":
            clauses.append("ext IN ('.docx', '.epub', '.pptx')")
        elif ext_group == "Text / Code":
            clauses.append("ext NOT IN ('.pdf', '.xlsx', '.xlsm', '.csv', '.docx', '.epub', '.pptx')")

        if category and category != "All":
            clauses.append("(topic_category = ? OR category = ?)")
            params.extend([category, category])

        if subcategory and subcategory != "All":
            clauses.append("subcategory = ?")
            params.append(subcategory)

        if needs_note_only:
            clauses.append("(user_notes IS NULL OR TRIM(user_notes) = '')")

        if not clauses:
            return "", params
        return "WHERE " + " AND ".join(clauses), params

    @staticmethod
    def _row_to_doc_result(row: sqlite3.Row) -> SearchResult:
        return SearchResult(
            doc_id=row["id"],
            path=Path(row["path"]),
            filename=row["filename"],
            ext=row["ext"],
            category=row["category"],
            size_bytes=row["size_bytes"],
            mtime_ns=row["mtime_ns"],
            page_count=row["page_count"],
            description=row["description"],
            keywords=row["keywords"],
            user_notes=row["user_notes"],
            preview_text=row["preview_text"],
            snippet=row["snippet"] or "",
            score=float(row["score"] or 0.0),
            is_link=False,
            topic_category=row["topic_category"] or row["category"] or "General Documents",
            subcategory=row["subcategory"] or "Notes & Files",
        )

    @staticmethod
    def _row_to_link_result(row: sqlite3.Row) -> SearchResult:
        platform = row["platform"]
        badge_map = {
            "YouTube": ".yt",
            "Instagram": ".ig",
            "LinkedIn": ".li",
            "Web": ".web",
        }
        return SearchResult(
            doc_id=row["id"],
            path=Path(row["url"]),
            filename=row["title"],
            ext=badge_map.get(platform, ".link"),
            category=platform,
            size_bytes=len((row["content"] or "").encode("utf-8")),
            mtime_ns=int(float(row["updated_at"]) * 1_000_000_000),
            page_count=None,
            description=row["description"],
            keywords=row["keywords"],
            user_notes=row["user_notes"],
            preview_text=row["content"] or "",
            snippet=row["snippet"] or "",
            score=float(row["score"] or 0.0),
            is_link=True,
            url=row["url"],
            author=row["author"] or "",
            topic_category=row["topic_category"] or "Saved Media",
            subcategory=row["subcategory"] or f"{platform} Links",
        )

    # ── RecallMobile <-> RecallDesk Bridge Methods ──────────────────────────────
    def get_mobile_item_count(self) -> int:
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM mobile_items").fetchone()[0])

    def get_document_row(self, doc_id: int) -> dict | None:
        with self._connect() as conn:
            r = conn.execute(
                "SELECT id, path, filename, ext, size_bytes FROM documents WHERE id = ?",
                (int(doc_id),),
            ).fetchone()
            return dict(r) if r else None

    def upsert_mobile_catalog(
        self,
        device_id: str,
        device_name: str,
        items: list[dict],
        *,
        replace_missing: bool = False,
    ) -> dict:
        clean_dev_id = (device_id or "android-phone").strip() or "android-phone"
        clean_dev_name = (device_name or "Phone").strip() or "Phone"
        now = time.time()
        upserted = 0
        removed = 0
        seen_paths: set[str] = set()

        with self._connect() as conn:
            for item in items:
                rpath = str(item.get("path") or "").strip()
                fname = str(item.get("name") or item.get("filename") or "").strip()
                if not rpath or not fname:
                    continue
                seen_paths.add(rpath)
                rel = str(item.get("relative_path") or rpath)
                raw_ext = str(item.get("ext") or "").strip().lower()
                ext = f".{raw_ext.lstrip('.')}" if raw_ext else ""
                cat = str(item.get("category") or "Phone Files").strip()
                size_b = int(item.get("size_bytes") or 0)
                mtime_ms = int(item.get("last_modified_ms") or item.get("mtime_ms") or 0)
                desc = str(item.get("summary") or item.get("description") or "").strip()
                kw = str(item.get("keywords") or "").strip()
                prev = str(item.get("preview_text") or desc)[:4000]

                existing = conn.execute(
                    "SELECT id FROM mobile_items WHERE device_id = ? AND remote_path = ?",
                    (clean_dev_id, rpath),
                ).fetchone()
                if existing:
                    row_id = int(existing["id"])
                    conn.execute(
                        """
                        UPDATE mobile_items
                        SET device_name = ?, relative_path = ?, filename = ?, ext = ?,
                            category = ?, size_bytes = ?, mtime_ms = ?, description = ?,
                            keywords = ?, preview_text = ?, synced_at = ?
                        WHERE id = ?
                        """,
                        (
                            clean_dev_name, rel, fname, ext, cat, size_b, mtime_ms,
                            desc, kw, prev, now, row_id,
                        ),
                    )
                    conn.execute("DELETE FROM mobile_items_fts WHERE rowid = ?", (row_id,))
                else:
                    cur = conn.execute(
                        """
                        INSERT INTO mobile_items (
                            device_id, device_name, remote_path, relative_path, filename,
                            ext, category, size_bytes, mtime_ms, description, keywords,
                            preview_text, synced_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            clean_dev_id, clean_dev_name, rpath, rel, fname, ext,
                            cat, size_b, mtime_ms, desc, kw, prev, now,
                        ),
                    )
                    row_id = int(cur.lastrowid)

                conn.execute(
                    """
                    INSERT INTO mobile_items_fts (rowid, filename, relative_path, category, description, keywords, preview_text)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (row_id, fname, rel, cat, desc, kw, prev),
                )
                upserted += 1

            if replace_missing and seen_paths:
                existing_rows = conn.execute(
                    "SELECT id, remote_path FROM mobile_items WHERE device_id = ?",
                    (clean_dev_id,),
                ).fetchall()
                for er in existing_rows:
                    if er["remote_path"] not in seen_paths:
                        conn.execute("DELETE FROM mobile_items_fts WHERE rowid = ?", (er["id"],))
                        conn.execute("DELETE FROM mobile_items WHERE id = ?", (er["id"],))
                        removed += 1

            total_mobile = int(conn.execute("SELECT COUNT(*) FROM mobile_items").fetchone()[0])
        return {"upserted": upserted, "removed": removed, "total_mobile": total_mobile}

    def export_bridge_catalog(
        self,
        *,
        since: float = 0.0,
        limit_docs: int = 2500,
        limit_links: int = 1500,
    ) -> dict:
        with self._connect() as conn:
            doc_rows = conn.execute(
                """
                SELECT id, path, filename, ext, category, topic_category, subcategory,
                       size_bytes, mtime_ns, description, keywords, user_notes,
                       preview_text, indexed_at
                FROM documents
                WHERE indexed_at >= ?
                ORDER BY mtime_ns DESC
                LIMIT ?
                """,
                (float(since), int(limit_docs)),
            ).fetchall()

            link_rows = conn.execute(
                """
                SELECT id, url, platform, title, author, description, keywords,
                       user_notes, content, topic_category, subcategory, updated_at
                FROM saved_links
                WHERE updated_at >= ?
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (float(since), int(limit_links)),
            ).fetchall()

            docs = [
                {
                    "id": int(r["id"]),
                    "path": r["path"],
                    "filename": r["filename"],
                    "ext": r["ext"],
                    "category": r["topic_category"] or r["category"],
                    "subcategory": r["subcategory"] or "",
                    "size_bytes": int(r["size_bytes"] or 0),
                    "mtime_ms": int((r["mtime_ns"] or 0) // 1_000_000),
                    "description": r["description"] or "",
                    "keywords": r["keywords"] or "",
                    "user_notes": r["user_notes"] or "",
                    "preview_text": (r["preview_text"] or "")[:2000],
                    "indexed_at": float(r["indexed_at"] or 0.0),
                }
                for r in doc_rows
            ]
            links = [
                {
                    "id": int(r["id"]),
                    "url": r["url"],
                    "platform": r["platform"],
                    "title": r["title"],
                    "author": r["author"] or "",
                    "category": r["topic_category"] or r["platform"],
                    "subcategory": r["subcategory"] or "",
                    "description": r["description"] or "",
                    "keywords": r["keywords"] or "",
                    "user_notes": r["user_notes"] or "",
                    "preview_text": (r["content"] or "")[:2000],
                    "updated_at": float(r["updated_at"] or 0.0),
                }
                for r in link_rows
            ]
        return {
            "docs": docs,
            "links": links,
            "server_time": time.time(),
        }

    def _search_mobile_items(
        self,
        query: str,
        *,
        ext_group: str = "All",
        category: str = "All",
        limit: int = 100,
    ) -> list[SearchResult]:
        clauses: list[str] = []
        params: list[str] = []
        if ext_group == "PDF":
            clauses.append("m.ext = '.pdf'")
        elif ext_group == "Excel":
            clauses.append("m.ext IN ('.xlsx', '.xlsm', '.csv')")
        elif ext_group == "Word / ePub / PPT":
            clauses.append("m.ext IN ('.docx', '.epub', '.pptx')")
        elif ext_group == "Text / Code":
            clauses.append("m.ext NOT IN ('.pdf', '.xlsx', '.xlsm', '.csv', '.docx', '.epub', '.pptx')")
        if category and category != "All":
            clauses.append("m.category LIKE ?")
            params.append(f"%{category}%")

        fts_candidates = _build_fts_queries(query)
        with self._connect() as conn:
            if not fts_candidates:
                where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
                rows = conn.execute(
                    f"""
                    SELECT m.id, m.device_name, m.remote_path, m.relative_path, m.filename,
                           m.ext, m.category, m.size_bytes, m.mtime_ms, m.description,
                           m.keywords, m.preview_text, 0.0 AS score
                    FROM mobile_items m
                    {where}
                    ORDER BY m.mtime_ms DESC
                    LIMIT ?
                    """,
                    (*params, limit),
                ).fetchall()
                return [self._row_to_mobile_result(r) for r in rows]

            extra = ("AND " + " AND ".join(clauses)) if clauses else ""
            for fts_q in fts_candidates:
                try:
                    rows = conn.execute(
                        f"""
                        SELECT m.id, m.device_name, m.remote_path, m.relative_path, m.filename,
                               m.ext, m.category, m.size_bytes, m.mtime_ms, m.description,
                               m.keywords, m.preview_text,
                               bm25(mobile_items_fts, 6.0, 3.0, 2.0, 4.0, 4.0, 1.0) AS score
                        FROM mobile_items_fts
                        JOIN mobile_items m ON m.id = mobile_items_fts.rowid
                        WHERE mobile_items_fts MATCH ?
                        {extra}
                        ORDER BY score ASC, m.mtime_ms DESC
                        LIMIT ?
                        """,
                        (fts_q, *params, limit),
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = []
                if rows:
                    return [self._row_to_mobile_result(r) for r in rows]

            like_val = f"%{query.strip()}%"
            rows = conn.execute(
                f"""
                SELECT m.id, m.device_name, m.remote_path, m.relative_path, m.filename,
                       m.ext, m.category, m.size_bytes, m.mtime_ms, m.description,
                       m.keywords, m.preview_text, 0.0 AS score
                FROM mobile_items m
                WHERE (m.filename LIKE ? OR m.relative_path LIKE ? OR m.description LIKE ? OR m.keywords LIKE ?)
                {extra}
                ORDER BY m.mtime_ms DESC
                LIMIT ?
                """,
                (like_val, like_val, like_val, like_val, *params, limit),
            ).fetchall()
            return [self._row_to_mobile_result(r) for r in rows]

    @staticmethod
    def _row_to_mobile_result(row: sqlite3.Row) -> SearchResult:
        dev = str(row["device_name"] or "Phone")
        return SearchResult(
            doc_id=int(row["id"]),
            path=Path(row["remote_path"]),
            filename=f"{row['filename']}",
            ext=row["ext"] or "",
            category=f"Phone ({dev})",
            size_bytes=int(row["size_bytes"] or 0),
            mtime_ns=int(row["mtime_ms"] or 0) * 1_000_000,
            page_count=None,
            description=f"[On {dev}] {row['relative_path']} — {row['description']}".strip(" —"),
            keywords=row["keywords"] or "",
            user_notes="",
            preview_text=row["preview_text"] or "",
            snippet="",
            score=float(row["score"] or 0.0),
            is_link=False,
            topic_category="Phone Files",
            subcategory=row["category"] or "Phone",
            is_phone=True,
            source_device=dev,
        )
