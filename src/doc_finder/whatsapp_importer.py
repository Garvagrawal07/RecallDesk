"""Import and summarize shared links from exported WhatsApp chats (.txt or .zip)."""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from doc_finder.database import DocumentDatabase
from doc_finder.link_extractor import (
    detect_platform,
    extract_link_info,
    normalize_url,
    summarize_link_payload,
)


_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_WA_ANDROID_RE = re.compile(
    r"^(\d{1,2}/\d{1,2}/\d{2,4},\s*\d{1,2}:\d{2}(?:\s*[apAP][mM])?)\s*-\s*([^:]+):\s*(.*)$"
)
_WA_IOS_RE = re.compile(
    r"^\[(\d{1,2}/\d{1,2}/\d{2,4},\s*\d{1,2}:\d{2}(?::\d{2})?(?:\s*[apAP][mM])?)\]\s*([^:]+):\s*(.*)$"
)


@dataclass(frozen=True)
class WhatsAppLinkItem:
    url: str
    sender: str
    date_str: str
    message_context: str


@dataclass(frozen=True)
class WhatsAppImportStats:
    messages_scanned: int
    links_found: int
    imported: int
    errors: int


def parse_whatsapp_text(chat_text: str) -> list[WhatsAppLinkItem]:
    """Parse Android/iOS WhatsApp chat export text and extract unique URLs with context."""
    records: list[tuple[str, str, str]] = []  # (date_str, sender, full_message)
    current_date = ""
    current_sender = ""
    current_lines: list[str] = []

    def flush() -> None:
        if current_lines:
            records.append((current_date, current_sender, "\n".join(current_lines)))

    for raw_line in chat_text.splitlines():
        line = raw_line.lstrip("\ufeff").strip()
        if not line:
            continue
        m = _WA_ANDROID_RE.match(line) or _WA_IOS_RE.match(line)
        if m:
            flush()
            current_date = m.group(1).strip()
            current_sender = m.group(2).strip()
            current_lines = [m.group(3).strip()]
        else:
            if current_lines:
                current_lines.append(line)
            else:
                current_lines = [line]
    flush()

    seen_urls: dict[str, WhatsAppLinkItem] = {}
    for date_str, sender, message in records:
        if "<media omitted>" in message.lower():
            continue
        urls = _URL_RE.findall(message)
        if not urls:
            continue
        context = _URL_RE.sub("", message).strip(" -:\n\t")
        context = re.sub(r"\s+", " ", context)
        for raw_url in urls:
            clean_url = normalize_url(raw_url.rstrip(".,);]"))
            if not clean_url or clean_url in seen_urls:
                continue
            seen_urls[clean_url] = WhatsAppLinkItem(
                url=clean_url,
                sender=sender,
                date_str=date_str,
                message_context=context,
            )
    return list(seen_urls.values())


def read_whatsapp_export(export_path: Path) -> str:
    """Read raw chat text from a .txt file, .zip export, or directory containing .txt."""
    if export_path.is_dir():
        txt_files = sorted(export_path.glob("*.txt"))
        if not txt_files:
            raise ValueError(f"No WhatsApp .txt chat file found in: {export_path}")
        return "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in txt_files)

    if export_path.suffix.lower() == ".zip":
        with zipfile.ZipFile(export_path, "r") as zf:
            txt_names = [n for n in zf.namelist() if n.lower().endswith(".txt")]
            if not txt_names:
                raise ValueError("No .txt chat file found inside the WhatsApp .zip archive.")
            parts = [zf.read(n).decode("utf-8", errors="ignore") for n in txt_names]
            return "\n".join(parts)

    return export_path.read_text(encoding="utf-8", errors="ignore")


def import_whatsapp_chat(
    db: DocumentDatabase,
    export_path: Path,
    *,
    fetch_remote: bool = True,
    on_progress: Callable[[str], None] | None = None,
) -> WhatsAppImportStats:
    """Extract links from a WhatsApp chat export and save + summarize them in RecallDesk."""
    chat_text = read_whatsapp_export(export_path)
    items = parse_whatsapp_text(chat_text)
    total = len(items)
    imported = 0
    errors = 0

    for idx, item in enumerate(items, start=1):
        if on_progress:
            on_progress(f"Importing WhatsApp link ({idx}/{total}): {item.url[:55]}")
        note_parts = ["WhatsApp"]
        if item.sender:
            note_parts.append(f"from {item.sender}")
        if item.date_str:
            note_parts.append(f"on {item.date_str}")
        if item.message_context:
            note_parts.append(f"— {item.message_context}")
        combined_note = " ".join(note_parts)

        try:
            if fetch_remote:
                info = extract_link_info(item.url, user_note=item.message_context, timeout=6.0)
            else:
                info = summarize_link_payload(
                    url=item.url,
                    platform=detect_platform(item.url),
                    title="",
                    author=item.sender,
                    body_text="",
                    shared_note=item.message_context,
                    fetch_note="Imported from WhatsApp chat",
                )

            keywords = info.keywords
            if "whatsapp" not in keywords.lower():
                keywords = f"whatsapp, {keywords}".strip(", ")

            db.upsert_link(
                url=info.url,
                platform=info.platform,
                title=info.title,
                author=info.author or item.sender,
                description=info.description,
                keywords=keywords,
                content=info.content,
                user_notes=combined_note,
            )
            imported += 1
        except Exception:
            errors += 1

    return WhatsAppImportStats(
        messages_scanned=len(chat_text.splitlines()),
        links_found=total,
        imported=imported,
        errors=errors,
    )
