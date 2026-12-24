"""Universal PKM-ready Markdown (.md) export for Obsidian, Capacities, Logseq, and Notion."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from doc_finder.database import SearchResult

_INVALID_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_WHITESPACE_RE = re.compile(r"\s+")


def _yaml_scalar(value: str) -> str:
    """Serialize a string as a safe double-quoted YAML scalar."""
    return json.dumps(value, ensure_ascii=False)


def _format_iso_date(mtime_ns: int) -> str:
    try:
        return datetime.fromtimestamp(mtime_ns / 1_000_000_000).strftime("%Y-%m-%d")
    except Exception:
        return datetime.now().strftime("%Y-%m-%d")


def _format_display_date(mtime_ns: int) -> str:
    try:
        return datetime.fromtimestamp(mtime_ns / 1_000_000_000).strftime("%d %b %Y")
    except Exception:
        return ""


def _resolve_title(item: SearchResult) -> str:
    raw = (item.filename or "").strip()
    if raw:
        return raw
    if item.is_link and item.url:
        return item.url
    return item.path.name or f"RecallDesk Item {item.doc_id}"


def suggest_markdown_filename(item: SearchResult) -> str:
    """Return a clean, cross-platform `.md` filename for an item."""
    title = _resolve_title(item)
    stem = Path(title).stem if not item.is_link and Path(title).suffix else title
    cleaned = _INVALID_FILENAME_RE.sub(" ", stem)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip(" ._-")
    if not cleaned:
        cleaned = f"recalldesk-{'link' if item.is_link else 'doc'}-{item.doc_id}"
    return f"{cleaned[:96].rstrip(' ._-')}.md"


def format_item_markdown(item: SearchResult) -> str:
    """Render a SearchResult as PKM-friendly Markdown with YAML frontmatter."""
    title = _resolve_title(item)
    source = item.url.strip() if item.is_link else str(item.path)
    iso_date = _format_iso_date(item.mtime_ns)
    disp_date = _format_display_date(item.mtime_ns)
    topics = [k.strip() for k in (item.keywords or "").split(",") if k.strip()]

    fm_lines = [
        "---",
        f"title: {_yaml_scalar(title)}",
        f"kind: {_yaml_scalar('link' if item.is_link else 'document')}",
        f"category: {_yaml_scalar(item.category)}",
        f"source: {_yaml_scalar(source)}",
        f"date: {iso_date}",
    ]
    if item.author.strip():
        fm_lines.append(f"author: {_yaml_scalar(item.author.strip())}")
    if topics:
        fm_lines.append("topics:")
        for topic in topics:
            fm_lines.append(f"  - {_yaml_scalar(topic)}")
    fm_lines.append("exported_from: \"RecallDesk\"")
    fm_lines.append("---")

    body_lines = [f"# {title}", ""]

    meta_parts = [f"**Category:** {item.category}"]
    if item.author.strip():
        meta_parts.append(f"**Author:** {item.author.strip()}")
    if disp_date:
        meta_parts.append(f"**Date:** {disp_date}")
    if source:
        label = "URL" if item.is_link else "Path"
        meta_parts.append(f"**{label}:** {source}")
    body_lines.append(" · ".join(meta_parts))

    if topics:
        tags_line = " ".join(f"`{t}`" for t in topics)
        body_lines.extend(["", f"**Topics:** {tags_line}"])

    if item.description.strip():
        body_lines.extend(["", "## Summary", "", item.description.strip()])

    if item.user_notes.strip():
        body_lines.extend(["", "## Your Note", "", item.user_notes.strip()])

    preview = (item.preview_text or "").strip()
    if preview and preview.lower() != item.category.lower():
        body_lines.extend(["", "## Description / Transcript", "", preview])

    body_lines.append("")
    return "\n".join(fm_lines) + "\n\n" + "\n".join(body_lines)


def export_item_to_markdown(item: SearchResult, dest_path: Path) -> Path:
    """Write a single item as UTF-8 `.md` to `dest_path`."""
    target = dest_path if dest_path.suffix.lower() == ".md" else dest_path.with_suffix(".md")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(format_item_markdown(item), encoding="utf-8")
    return target


def export_items_to_folder(items: list[SearchResult], dest_dir: Path) -> list[Path]:
    """Export multiple items into `dest_dir` as separate `.md` files without clobbering collisions."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    used_names: set[str] = set()

    for item in items:
        base_name = suggest_markdown_filename(item)
        stem = Path(base_name).stem
        candidate = dest_dir / base_name
        counter = 2
        while candidate.name.lower() in used_names or candidate.exists():
            candidate = dest_dir / f"{stem} ({counter}).md"
            counter += 1
        used_names.add(candidate.name.lower())
        written.append(export_item_to_markdown(item, candidate))

    return written
