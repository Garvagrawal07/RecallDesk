"""Generate concise human-readable descriptions, topic keywords, and categories."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from doc_finder.extractor import ExtractedDocument


_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
    "have", "has", "had", "not", "but", "you", "your", "can", "will", "all",
    "any", "into", "out", "use", "used", "using", "such", "also", "other",
    "more", "than", "then", "when", "where", "which", "who", "whom", "what",
    "how", "why", "their", "there", "these", "those", "been", "being", "its",
    "may", "might", "shall", "should", "would", "could", "about", "above",
    "below", "between", "under", "over", "after", "before", "during", "each",
    "both", "few", "most", "some", "only", "same", "own", "very", "just",
    "page", "chapter", "section", "part", "unit", "table", "figure", "note",
    "notes", "sheet", "file", "document", "pdf", "www", "http", "https", "com",
    "org", "net", "edu", "true", "false", "none", "null", "per", "etc",
}

_TOKEN_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{2,28}")
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_PAGE_NOISE_RE = re.compile(r"^(page\s*\d+(\s*of\s*\d+)?|\d+(\.\d+)*)$", re.IGNORECASE)


@dataclass(frozen=True)
class DocumentSummary:
    description: str
    keywords: str
    category: str
    preview_text: str


def infer_category(path: Path) -> str:
    lower = path.as_posix().lower()
    if "/study/ca_final" in lower or "/ca final" in lower:
        return "CA Final"
    if "/study/cfa" in lower or "/cfa" in lower:
        return "CFA L1"
    if "/work/busy" in lower or "busy_directory" in lower:
        return "Busy / Formats"
    if "/study/" in lower:
        return "Study"
    if "/work/" in lower:
        return "Work"
    if "/personal" in lower:
        return "Personal"
    if "/dev/" in lower or "/projects/" in lower:
        return "Dev / Code"
    if "/downloads/" in lower:
        return "Downloads"
    if "/documents/" in lower:
        return "Documents"
    return path.parent.name or "Other"


def _is_useful_line(line: str) -> bool:
    stripped = line.strip()
    if len(stripped) < 20:
        return False
    if _PAGE_NOISE_RE.match(stripped):
        return False
    alpha_count = sum(ch.isalpha() for ch in stripped)
    return alpha_count >= max(10, int(len(stripped) * 0.45))


_NOISE_TITLES = {"(anonymous)", "anonymous", "untitled", "document", "presentation1", "book1"}

def build_description(path: Path, doc: ExtractedDocument) -> str:
    """Create a crisp 1-2 sentence summary describing what the document is about."""
    parts: list[str] = []
    clean_stem = re.sub(r"[_-]+", " ", path.stem).strip()

    hint = doc.title_hint.strip()
    if (
        hint
        and hint.lower() not in _NOISE_TITLES
        and not hint.lower().startswith("microsoft word -")
        and hint.lower() not in clean_stem.lower()
    ):
        parts.append(hint[:110])

    if doc.text:
        candidate_lines = [
            _URL_RE.sub("", ln).strip(" -|•\t")
            for ln in doc.text[:6000].splitlines()
        ]
        good_lines = [ln for ln in candidate_lines if _is_useful_line(ln)]

        joined = " ".join(good_lines[:6])
        sentences = re.split(r"(?<=[.!?])\s+", joined)
        summary_body = ""
        for sent in sentences:
            sent = sent.strip()
            if len(sent) < 20:
                continue
            if len(summary_body) + len(sent) + 1 <= 240:
                summary_body = f"{summary_body} {sent}".strip()
            else:
                if not summary_body:
                    summary_body = sent[:237].rstrip() + "…"
                break

        if not summary_body and good_lines:
            summary_body = good_lines[0][:237].rstrip()
            if len(good_lines[0]) > 237:
                summary_body += "…"

        if summary_body:
            parts.append(summary_body)

    if not parts:
        if doc.file_type in {"INSTAGRAM", "LINKEDIN", "YOUTUBE", "WEB"}:
            return f"{doc.file_type.title()} link saved — click Edit to add summary or topics."
        if doc.file_type in {"PNG", "JPG", "JPEG", "WEBP", "BMP", "GIF", "TIF", "TIFF"}:
            return f"{doc.file_type} image '{clean_stem}' — preview thumbnail available."
        if doc.file_type in {"MP4", "MOV", "MKV", "AVI", "WEBM", "M4V", "3GP"}:
            return f"{doc.file_type} video '{clean_stem}' — frame preview & playback available."
        page_note = f" ({doc.page_count} pages)" if doc.page_count else ""
        return f"{doc.file_type} document '{clean_stem}'{page_note} — no extractable text (possibly scanned image)."

    desc = " — ".join(parts)
    if len(desc) > 280:
        desc = desc[:277].rstrip() + "…"
    return desc


def extract_keywords(path: Path, doc: ExtractedDocument, limit: int = 12) -> str:
    """Extract weighted top topic keywords from filename, title, and document text."""
    counts: Counter[str] = Counter()

    def add_tokens(text: str, weight: int) -> None:
        for raw in _TOKEN_RE.findall(text.lower()):
            tok = raw.strip("_-")
            if len(tok) < 3 or tok in _STOPWORDS or tok.isdigit():
                continue
            counts[tok] += weight

    add_tokens(path.stem, weight=5)
    if doc.title_hint:
        add_tokens(doc.title_hint, weight=4)
    if doc.text:
        add_tokens(doc.text[:3000], weight=2)
        add_tokens(doc.text[3000:40000], weight=1)

    top = [word for word, _ in counts.most_common(limit)]
    return ", ".join(top)


def summarize_document(path: Path, doc: ExtractedDocument) -> DocumentSummary:
    return DocumentSummary(
        description=build_description(path, doc),
        keywords=extract_keywords(path, doc),
        category=infer_category(path),
        preview_text=doc.text[:4000] if doc.text else "",
    )
