"""Parse and format RecallDesk item details into Transcript, Metadata, Summary, and Insights cards."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from doc_finder.database import SearchResult


_TRANSCRIPT_HEADER_RE = re.compile(r"(?:^|\n)Transcript:\s*\n?", re.IGNORECASE)
_META_LINE_RE = re.compile(r"^\[Meta\]\s*(.+)$", re.IGNORECASE | re.MULTILINE)
_META_PAIR_RE = re.compile(r"\b(Duration|Date|Likes|Comments|Views|Username|Thumbnail)\s*:\s*([^|\n]+)", re.IGNORECASE)


@dataclass(frozen=True)
class StructuredDetail:
    transcript_range: str
    transcript_text: str
    metadata_bullets: list[str]
    thumbnail_url: str
    summary_text: str
    insights: list[str]


def _format_size(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def _format_date(mtime_ns: int) -> str:
    if not mtime_ns:
        return "—"
    dt = datetime.fromtimestamp(mtime_ns / 1_000_000_000)
    return dt.strftime("%b %d, %Y")


def _clean_sentences(text: str) -> list[str]:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean:
        return []
    parts = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean) if len(s.strip()) >= 14]
    return parts


def build_structured_detail(item: "SearchResult") -> StructuredDetail:
    """Build the 4 visual sections (Transcript, Metadata, Summary, Insights) for any item."""
    raw_preview = (item.preview_text or "").strip()
    meta_kv: dict[str, str] = {}

    for m in _META_LINE_RE.finditer(raw_preview):
        line = m.group(1)
        for pair in _META_PAIR_RE.finditer(line):
            meta_kv[pair.group(1).strip().lower()] = pair.group(2).strip()

    cleaned_body = _META_LINE_RE.sub("", raw_preview).strip()
    t_split = _TRANSCRIPT_HEADER_RE.split(cleaned_body, maxsplit=1)
    if len(t_split) == 2:
        transcript_body = t_split[1].strip()
    else:
        transcript_body = cleaned_body

    duration_val = meta_kv.get("duration", "")
    transcript_range = f"00:00 – {duration_val}" if duration_val else (f"{item.page_count} pages" if item.page_count else "")

    bullets: list[str] = []
    if duration_val:
        bullets.append(f"Duration: {duration_val}")
    elif not item.is_link:
        bullets.append(f"Format & Size: {(item.ext.lstrip('.').upper() or 'FILE')} · {_format_size(item.size_bytes)}")
    else:
        bullets.append(f"Source: {item.category}")

    date_val = meta_kv.get("date") or _format_date(item.mtime_ns)
    bullets.append(f"Date: {date_val}")

    user_val = meta_kv.get("username") or item.author.strip()
    if user_val:
        if not user_val.startswith("@") and item.category in {"Instagram", "YouTube"} and " " not in user_val:
            user_val = f"@{user_val}"
        bullets.append(f"Username: {user_val}")
    elif item.is_phone and item.source_device:
        bullets.append(f"Device: {item.source_device}")
    elif item.topic_category:
        bullets.append(f"Category: {item.topic_category}")

    engagement_parts = []
    if meta_kv.get("likes"):
        engagement_parts.append(f"Likes: {meta_kv['likes']}")
    if meta_kv.get("comments"):
        engagement_parts.append(f"Comments: {meta_kv['comments']}")
    if meta_kv.get("views") and not engagement_parts:
        engagement_parts.append(f"Views: {meta_kv['views']}")
    if engagement_parts:
        bullets.append(" · ".join(engagement_parts))
    elif item.page_count:
        bullets.append(f"Pages: {item.page_count}")

    summary_text = (item.description or "").strip()
    if not summary_text:
        sents = _clean_sentences(transcript_body)
        summary_text = " ".join(sents[:2]) if sents else (item.filename or "Saved reference item.")

    insights: list[str] = []
    if item.user_notes.strip():
        note_clean = re.sub(r"\s+", " ", item.user_notes.strip())
        insights.append(f"Note: {note_clean[:95]}{'…' if len(note_clean) > 95 else ''}")

    cat_line = f"{item.topic_category} ({item.subcategory})" if item.topic_category and item.subcategory else (item.topic_category or item.category)
    if cat_line:
        insights.append(f"Organized under {cat_line}")

    kws = [k.strip() for k in (item.keywords or "").split(",") if k.strip()][:4]
    if kws:
        insights.append(f"Key topics: {', '.join(kws)}")

    if item.is_link and transcript_body and transcript_body.lower() != item.category.lower():
        insights.append("Caption / transcript indexed for instant keyword search")
    elif not item.is_link and item.page_count:
        insights.append(f"Full text across {item.page_count} page(s) indexed for offline search")
    elif item.is_phone:
        insights.append("Synced across Phone & PC bridge without VPN")
    else:
        insights.append("Searchable across RecallDesk & RecallMobile")

    return StructuredDetail(
        transcript_range=transcript_range,
        transcript_text=transcript_body,
        metadata_bullets=bullets[:4],
        thumbnail_url=meta_kv.get("thumbnail", ""),
        summary_text=summary_text,
        insights=insights[:4],
    )
