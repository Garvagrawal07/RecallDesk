"""Sanitized user feedback summary & archive builder for RecallDesk."""

from __future__ import annotations

import datetime as dt
import json
import platform
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from doc_finder import __version__
from doc_finder.auth import get_active_account
from doc_finder.cloud_backup import resolve_cloud_backup_dir
from doc_finder.licensing import load_and_verify_installed_license
from doc_finder.paths import get_user_data_dir

if TYPE_CHECKING:
    from doc_finder.database import DocumentDatabase

FEEDBACK_CATEGORIES = (
    "Bug Report",
    "Feature Idea",
    "Sync / Reel Issue",
    "UI / UX",
)


@dataclass(frozen=True)
class FeedbackArchiveResult:
    archive_path: Path
    summary_text: str
    login_id: str
    created_utc: str


def collect_sanitized_diagnostics(db: DocumentDatabase) -> dict:
    """Return environment & index counts strictly free of tokens, passwords, and item content."""
    acct = get_active_account(db)
    lic = load_and_verify_installed_license(db)
    doc_cnt, link_cnt, _cats = db.get_stats()
    phone_cnt = db.get_mobile_item_count()
    cloud_dir = resolve_cloud_backup_dir(db)
    return {
        "app": "RecallDesk",
        "version": __version__,
        "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "login_id": acct.login_id if acct else "anonymous",
        "device_id": lic.device_id,
        "license_state": "trial" if lic.is_trial else ("active" if lic.valid else "locked"),
        "docs_count": int(doc_cnt),
        "links_count": int(link_cnt),
        "phone_count": int(phone_cnt),
        "cloud_backup_configured": cloud_dir is not None,
        "remote_tunnel_enabled": db.get_setting("remote_tunnel_enabled", "1") != "0",
        "captured_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def build_feedback_text(
    db: DocumentDatabase,
    *,
    category: str,
    summary: str,
    details: str,
    include_diagnostics: bool = True,
) -> str:
    """Format a ready-to-share plain-text feedback report (no secrets or user content)."""
    cat = (category or "Bug Report").strip()
    head = (summary or "").strip()
    if not head:
        raise ValueError("Please enter a brief summary for your feedback.")
    body = (details or "").strip() or "(No extra details provided)"
    acct = get_active_account(db)
    login_id = acct.login_id if acct else "anonymous"

    lines = [
        f"RecallDesk Feedback — [{cat}]",
        f"From User: {login_id}",
        f"Summary: {head}",
        "",
        "Details:",
        body,
    ]
    if include_diagnostics:
        diag = collect_sanitized_diagnostics(db)
        lines.extend(
            [
                "",
                "Sanitized Diagnostics:",
                f"- Version: {diag['version']} ({diag['os']})",
                f"- Device ID: {diag['device_id']} ({diag['license_state']})",
                f"- Library Counts: {diag['docs_count']} docs, {diag['links_count']} links, {diag['phone_count']} mobile items",
                f"- Own Cloud Folder Backup: {'Enabled' if diag['cloud_backup_configured'] else 'Not configured'}",
                f"- 24h Remote Sync: {'Enabled' if diag['remote_tunnel_enabled'] else 'Disabled'}",
                f"- Captured UTC: {diag['captured_utc']}",
            ]
        )
    return "\n".join(lines)


def create_feedback_archive(
    db: DocumentDatabase,
    *,
    category: str,
    summary: str,
    details: str,
    include_diagnostics: bool = True,
    out_dir: Path | None = None,
) -> FeedbackArchiveResult:
    """Save a timestamped .zip feedback package cleanly under %LOCALAPPDATA%\\RecallDesk\\feedback\\."""
    text_report = build_feedback_text(
        db,
        category=category,
        summary=summary,
        details=details,
        include_diagnostics=include_diagnostics,
    )
    diag = collect_sanitized_diagnostics(db) if include_diagnostics else {}
    acct = get_active_account(db)
    login_id = acct.login_id if acct else "user"
    now_dt = dt.datetime.now(dt.timezone.utc)
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    stamp = now_dt.strftime("%Y%m%d_%H%M%S")

    target_dir = out_dir if out_dir is not None else (get_user_data_dir() / "feedback")
    target_dir.mkdir(parents=True, exist_ok=True)
    archive_path = target_dir / f"RecallDesk_Feedback_{login_id}_{stamp}.zip"

    payload = {
        "login_id": login_id,
        "category": (category or "Bug Report").strip(),
        "summary": (summary or "").strip(),
        "details": (details or "").strip(),
        "created_utc": now_iso,
        "diagnostics": diag,
    }
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("feedback.txt", text_report)
        zf.writestr("feedback.json", json.dumps(payload, indent=2))
        if include_diagnostics:
            zf.writestr("diagnostics.json", json.dumps(diag, indent=2))

    return FeedbackArchiveResult(
        archive_path=archive_path,
        summary_text=text_report,
        login_id=login_id,
        created_utc=now_iso,
    )
