"""Google Drive / Cloud backup and restore for RecallDesk database and mobile notes."""

from __future__ import annotations

import json
import os
import shutil
import socket
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from doc_finder import __version__
from doc_finder.database import DocumentDatabase
from doc_finder.paths import get_default_cloud_backup_dir, get_default_mobile_notes_dir

BACKUP_PREFIX = "RecallDesk_Backup_"
BACKUP_GLOB = "RecallDesk_Backup_*.zip"
DEFAULT_KEEP_BACKUPS = 10


@dataclass(frozen=True)
class BackupResult:
    """Summary of a completed Google Drive / Cloud backup archive."""

    archive_path: Path
    created_utc: str
    doc_count: int
    link_count: int
    notes_count: int
    size_bytes: int
    pruned_count: int


@dataclass(frozen=True)
class RestoreResult:
    """Summary of a completed backup restore."""

    source_archive: Path
    pre_restore_snapshot: Path
    restored_notes: int
    doc_count: int
    link_count: int


def resolve_cloud_backup_dir(db: DocumentDatabase) -> Path | None:
    """Return configured synced Cloud Backup directory (Google Drive / OneDrive) if enabled & mounted."""
    if db.get_setting("cloud_backup_enabled", "1") == "0":
        return None
    custom = db.get_setting("cloud_backup_dir", "").strip()
    if custom:
        candidate = Path(custom)
        try:
            if candidate.exists() or candidate.parent.exists():
                return candidate
        except OSError:
            return None
        return None
    return get_default_cloud_backup_dir()


def list_cloud_backups(backup_dir: Path | None) -> list[Path]:
    """Return RecallDesk backup zip archives sorted newest-first."""
    if backup_dir is None or not backup_dir.exists():
        return []
    try:
        items = [p for p in backup_dir.glob(BACKUP_GLOB) if p.is_file()]
    except OSError:
        return []
    return sorted(items, key=lambda p: p.name, reverse=True)


def should_run_auto_backup(db: DocumentDatabase, *, min_interval_hours: float = 24.0) -> bool:
    """Return True when daily Google Drive backup is enabled, mounted, and due."""
    target_dir = resolve_cloud_backup_dir(db)
    if target_dir is None:
        return False
    last_iso = db.get_setting("last_cloud_backup_utc", "").strip()
    if not last_iso:
        return True
    try:
        last_dt = datetime.fromisoformat(last_iso.replace("Z", "+00:00"))
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
        elapsed_hours = (datetime.now(timezone.utc) - last_dt).total_seconds() / 3600.0
        return elapsed_hours >= min_interval_hours
    except ValueError:
        return True


def _snapshot_sqlite_db(src_path: Path, dest_path: Path) -> None:
    """Create a transactionally consistent SQLite snapshot using the online backup API."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(src_path, timeout=30.0)) as src_conn:
        with closing(sqlite3.connect(dest_path, timeout=30.0)) as dst_conn:
            src_conn.backup(dst_conn)


def _prune_old_backups(backup_dir: Path, keep_latest: int) -> int:
    if keep_latest <= 0:
        return 0
    archives = list_cloud_backups(backup_dir)
    pruned = 0
    for stale in archives[keep_latest:]:
        try:
            stale.unlink()
            pruned += 1
        except OSError:
            continue
    return pruned


def create_cloud_backup(
    db: DocumentDatabase,
    *,
    backup_dir: Path | None = None,
    mobile_notes_dir: Path | None = None,
    keep_latest: int = DEFAULT_KEEP_BACKUPS,
) -> BackupResult:
    """Write a zipped consistent snapshot of SQLite DB + mobile notes to Google Drive / Cloud folder."""
    target_dir = backup_dir if backup_dir is not None else resolve_cloud_backup_dir(db)
    if target_dir is None:
        target_dir = get_default_cloud_backup_dir()
    if target_dir is None:
        raise ValueError("No Google Drive / Cloud Backup folder is configured or mounted.")

    target_dir.mkdir(parents=True, exist_ok=True)
    notes_dir = mobile_notes_dir if mobile_notes_dir is not None else get_default_mobile_notes_dir()

    now_local = datetime.now()
    now_utc = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    stamp = now_local.strftime("%Y%m%d_%H%M%S")
    archive_path = target_dir / f"{BACKUP_PREFIX}{stamp}.zip"
    counter = 2
    while archive_path.exists():
        archive_path = target_dir / f"{BACKUP_PREFIX}{stamp}_{counter}.zip"
        counter += 1

    doc_count, link_count, categories = db.get_stats()
    notes_count = 0

    with tempfile.TemporaryDirectory(prefix="recalldesk_bk_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        snap_db = tmp_root / "recalldesk.db"
        _snapshot_sqlite_db(db.db_path, snap_db)

        manifest = {
            "app": "RecallDesk",
            "version": __version__,
            "created_utc": now_utc,
            "hostname": socket.gethostname(),
            "doc_count": doc_count,
            "link_count": link_count,
            "categories": categories,
        }
        tmp_zip = tmp_root / "backup.zip"
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zf.write(snap_db, arcname="database/recalldesk.db")
            if notes_dir.exists():
                for note_file in sorted(notes_dir.glob("*.md")):
                    if note_file.is_file():
                        zf.write(note_file, arcname=f"mobile_notes/{note_file.name}")
                        notes_count += 1
            manifest["notes_count"] = notes_count
            zf.writestr("manifest.json", json.dumps(manifest, indent=2))

        tmp_dest = target_dir / f".{archive_path.name}.tmp"
        shutil.copy2(tmp_zip, tmp_dest)
        os.replace(tmp_dest, archive_path)

    pruned = _prune_old_backups(target_dir, keep_latest)
    size_bytes = archive_path.stat().st_size

    db.set_setting("last_cloud_backup_utc", now_utc)
    db.set_setting("last_cloud_backup_path", str(archive_path))
    return BackupResult(
        archive_path=archive_path,
        created_utc=now_utc,
        doc_count=doc_count,
        link_count=link_count,
        notes_count=notes_count,
        size_bytes=size_bytes,
        pruned_count=pruned,
    )


def restore_cloud_backup(
    db: DocumentDatabase,
    backup_path: Path,
    *,
    mobile_notes_dir: Path | None = None,
) -> RestoreResult:
    """Restore RecallDesk SQLite database & mobile notes from a .zip backup archive (or raw .db)."""
    src_path = Path(backup_path)
    if not src_path.is_file():
        raise FileNotFoundError(f"Backup file not found: {src_path}")

    notes_dir = mobile_notes_dir if mobile_notes_dir is not None else get_default_mobile_notes_dir()
    pre_restore = db.db_path.with_name(
        f"{db.db_path.stem}.pre_restore_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    )
    _snapshot_sqlite_db(db.db_path, pre_restore)

    restored_notes = 0
    with tempfile.TemporaryDirectory(prefix="recalldesk_restore_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        if src_path.suffix.lower() == ".zip":
            with zipfile.ZipFile(src_path, "r") as zf:
                members = zf.namelist()
                db_member = next(
                    (
                        m
                        for m in members
                        if m in {"database/recalldesk.db", "recalldesk.db"} or m.endswith(".db")
                    ),
                    None,
                )
                if not db_member:
                    raise ValueError("Backup archive does not contain a RecallDesk database.")
                extracted_db = tmp_root / "restore.db"
                extracted_db.write_bytes(zf.read(db_member))

                for m in members:
                    if not m.startswith("mobile_notes/") or not m.endswith(".md"):
                        continue
                    fname = Path(m).name
                    if not fname:
                        continue
                    notes_dir.mkdir(parents=True, exist_ok=True)
                    dest_note = notes_dir / fname
                    dest_note.write_bytes(zf.read(m))
                    restored_notes += 1
        else:
            extracted_db = src_path

        with closing(sqlite3.connect(extracted_db, timeout=15.0)) as check_conn:
            qc = check_conn.execute("PRAGMA quick_check").fetchone()
            if not qc or str(qc[0]).lower() != "ok":
                raise ValueError("Selected backup database failed SQLite integrity verification.")
            with closing(sqlite3.connect(db.db_path, timeout=30.0)) as dst_conn:
                check_conn.backup(dst_conn)

    doc_count, link_count, _cats = db.get_stats()
    return RestoreResult(
        source_archive=src_path,
        pre_restore_snapshot=pre_restore,
        restored_notes=restored_notes,
        doc_count=doc_count,
        link_count=link_count,
    )
