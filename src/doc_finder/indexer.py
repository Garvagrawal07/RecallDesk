"""Incremental folder scanner and background inbox updater."""

from __future__ import annotations

import json
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from doc_finder.database import DocumentDatabase
from doc_finder.extractor import extract_document, is_supported_file
from doc_finder.link_extractor import extract_link_info, parse_shared_input
from doc_finder.paths import (
    get_default_cloud_inbox_dir,
    get_default_link_inbox_dir,
    get_user_data_dir,
)
from doc_finder.summarizer import summarize_document


DEFAULT_LINK_INBOX_DIR = get_default_link_inbox_dir()

_SKIP_DIR_NAMES = {
    ".git", ".venv", "venv", "node_modules", "__pycache__", "__pypackages__",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".npm", ".cache", ".gradle", ".m2",
    "$recycle.bin", "system volume information", "inbox_links", "processed",
    "windows", "program files", "program files (x86)", "programdata",
    "recovery", "perflogs", "msocache", "boot", "appdata", "site-packages",
    "$windows.~bt", "$windows.~ws", "onedrivetemp",
}
_SKIP_FILE_PREFIXES = ("~$", ".")
_SKIP_FILE_NAMES = {"desktop.ini", "thumbs.db"}
_SKIP_EXTENSIONS = {".crdownload", ".part", ".tmp", ".opdownload"}


def _is_under_any_watch_folder(file_path: str, watch_folders: list[str]) -> bool:
    candidate = Path(file_path)
    for root_str in watch_folders:
        root = Path(root_str)
        try:
            if candidate.is_relative_to(root):
                return True
        except ValueError:
            continue
    return False


@dataclass(frozen=True)
class SyncStats:
    scanned: int
    added_or_updated: int
    removed: int
    links_imported: int
    errors: int


def _iter_candidate_files(
    watch_folders: list[str],
    on_progress: Callable[[str], None] | None = None,
) -> list[Path]:
    found: list[Path] = []
    seen: set[str] = set()
    now = time.time()
    app_data_dir = str(get_user_data_dir().resolve()).lower()

    for root_str in watch_folders:
        root = Path(root_str)
        if not root.exists():
            continue
        if on_progress:
            on_progress(f"Scanning: {root_str}…")
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [
                d for d in dirnames
                if d.lower() not in _SKIP_DIR_NAMES
                and not d.startswith(".")
                and str((Path(dirpath) / d).resolve()).lower() != app_data_dir
            ]
            for name in filenames:
                if name.startswith(_SKIP_FILE_PREFIXES) or name.lower() in _SKIP_FILE_NAMES:
                    continue
                path = Path(dirpath) / name
                if path.suffix.lower() in _SKIP_EXTENSIONS:
                    continue
                if not is_supported_file(path):
                    continue
                resolved = str(path)
                if resolved in seen:
                    continue
                try:
                    st = path.stat()
                except OSError:
                    continue
                if (now - st.st_mtime) < 3.0:
                    continue
                seen.add(resolved)
                found.append(path)
                if on_progress and len(found) % 250 == 0:
                    on_progress(f"Discovering files in {root_str}… ({len(found)} found)")
    return found


def resolve_cloud_inbox_dir(db: DocumentDatabase) -> Path | None:
    """Return configured synced Cloud Inbox directory (Google Drive / OneDrive) if enabled & mounted."""
    if db.get_setting("cloud_inbox_enabled", "1") == "0":
        return None
    custom = db.get_setting("cloud_inbox_dir", "").strip()
    if custom:
        candidate = Path(custom)
        try:
            if candidate.exists() or candidate.parent.exists():
                return candidate
        except OSError:
            return None
        return None
    return get_default_cloud_inbox_dir()


def import_link_inbox(
    db: DocumentDatabase,
    inbox_dir: Path = DEFAULT_LINK_INBOX_DIR,
) -> tuple[int, int]:
    """Import .txt/.url/.json/.md share files dropped in an inbox folder and archive them."""
    from doc_finder.share_server import save_shared_payload

    inbox_dir.mkdir(parents=True, exist_ok=True)
    processed_dir = inbox_dir / "processed"
    imported = 0
    errors = 0

    for item in sorted(inbox_dir.iterdir()):
        if not item.is_file() or item.suffix.lower() not in {".txt", ".url", ".json", ".md"}:
            continue
        try:
            raw_text = item.read_text(encoding="utf-8", errors="ignore").strip()
            if not raw_text:
                continue

            did_import = False
            if item.suffix.lower() == ".json":
                payload = json.loads(raw_text)
                entries = payload if isinstance(payload, list) else ([payload] if isinstance(payload, dict) else [])
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    raw_val = str(entry.get("url") or entry.get("text") or "").strip()
                    if not raw_val:
                        continue
                    save_shared_payload(
                        db,
                        raw_url_or_text=raw_val,
                        note=str(entry.get("note") or ""),
                        browser_title=str(entry.get("title") or ""),
                    )
                    imported += 1
                    did_import = True
            else:
                raw_lines = raw_text.splitlines()
                for line in raw_lines:
                    clean_line = line.strip()
                    if clean_line.upper().startswith("URL="):
                        clean_line = clean_line[4:].strip()
                    url, _note = parse_shared_input(clean_line)
                    if not url:
                        continue
                    did_import = True
                    info = extract_link_info(clean_line)
                    db.upsert_link(
                        url=info.url,
                        platform=info.platform,
                        title=info.title,
                        author=info.author,
                        description=info.description,
                        keywords=info.keywords,
                        content=info.content,
                        user_notes="",
                    )
                    imported += 1

                if not did_import and item.suffix.lower() in {".txt", ".md"}:
                    save_shared_payload(
                        db,
                        raw_url_or_text=raw_text,
                        note="",
                        browser_title=item.stem.replace("_", " ").strip(),
                    )
                    imported += 1
                    did_import = True

            if did_import:
                processed_dir.mkdir(parents=True, exist_ok=True)
                dest = processed_dir / f"{int(time.time())}_{item.name}"
                if dest.exists():
                    dest = processed_dir / f"{int(time.time() * 1000)}_{item.name}"
                shutil.move(str(item), str(dest))
        except Exception:
            errors += 1

    return imported, errors


def import_cloud_inbox(
    db: DocumentDatabase,
    cloud_dir: Path | None = None,
) -> tuple[int, int]:
    """Import items dropped into the synced Cloud Inbox (e.g. Google Drive/RecallDesk Inbox)."""
    target = cloud_dir if cloud_dir is not None else resolve_cloud_inbox_dir(db)
    if target is None:
        return 0, 0
    try:
        if not target.exists() and not target.parent.exists():
            return 0, 0
    except OSError:
        return 0, 0
    return import_link_inbox(db, inbox_dir=target)


def sync_database(
    db: DocumentDatabase,
    *,
    inbox_dir: Path = DEFAULT_LINK_INBOX_DIR,
    cloud_inbox_dir: Path | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> SyncStats:
    """Incrementally index new/modified files, prune missing ones, and import link inbox."""
    watch_folders = db.get_watch_folders()
    existing = db.get_indexed_signatures()
    candidates = _iter_candidate_files(watch_folders, on_progress=on_progress)
    candidate_paths = {str(p) for p in candidates}

    removed_paths = [
        p for p in existing
        if p not in candidate_paths and (
            not Path(p).exists()
            or not _is_under_any_watch_folder(p, watch_folders)
        )
    ]
    if removed_paths:
        db.delete_paths(removed_paths)

    updated = 0
    errors = 0
    total = len(candidates)

    for idx, path in enumerate(candidates, start=1):
        path_str = str(path)
        try:
            st = path.stat()
        except OSError:
            continue

        sig = existing.get(path_str)
        if sig and sig[1] == st.st_size and sig[2] == st.st_mtime_ns:
            continue

        if on_progress:
            on_progress(f"Reading ({idx}/{total}): {path.name}")

        try:
            extracted = extract_document(path)
            summary = summarize_document(path, extracted)
            db.upsert_document(
                path=path,
                size_bytes=st.st_size,
                mtime_ns=st.st_mtime_ns,
                page_count=extracted.page_count,
                category=summary.category,
                description=summary.description,
                keywords=summary.keywords,
                preview_text=summary.preview_text,
                content=extracted.text,
            )
            updated += 1
        except Exception:
            errors += 1

    links_imported, link_errors = import_link_inbox(db, inbox_dir=inbox_dir)
    errors += link_errors
    if cloud_inbox_dir is not None:
        cloud_imported, cloud_errors = import_cloud_inbox(db, cloud_dir=cloud_inbox_dir)
        links_imported += cloud_imported
        errors += cloud_errors

    return SyncStats(
        scanned=total,
        added_or_updated=updated,
        removed=len(removed_paths),
        links_imported=links_imported,
        errors=errors,
    )
