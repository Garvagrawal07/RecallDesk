"""Text extraction across PDFs, Office documents, ePubs, HTML, and text/code files."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


MAX_TEXT_CHARS = 400_000
MAX_PDF_PAGES = 150
MAX_XLSX_SHEETS = 25
MAX_XLSX_ROWS_PER_SHEET = 300
MAX_ZIP_ENTRY_BYTES = 10 * 1024 * 1024


def _read_zip_entry_safe(zf: zipfile.ZipFile, name: str, max_bytes: int = MAX_ZIP_ENTRY_BYTES) -> bytes:
    info = zf.getinfo(name)
    if info.file_size > max_bytes:
        raise ValueError(f"Zip entry too large ({info.file_size} bytes): {name}")
    with zf.open(info, "r") as fh:
        data = fh.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"Zip entry exceeded {max_bytes} bytes: {name}")
    return data

TEXT_EXTENSIONS = {
    ".txt", ".md", ".csv", ".json", ".py", ".ps1", ".bat", ".sh",
    ".sql", ".xml", ".yaml", ".yml", ".log", ".ini", ".toml", ".ts", ".tsx", ".js",
}
HTML_EXTENSIONS = {".html", ".htm"}
SPREADSHEET_EXTENSIONS = {".xlsx", ".xlsm"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".3gp"}
SUPPORTED_EXTENSIONS = (
    {".pdf", ".docx", ".pptx", ".epub"}
    | SPREADSHEET_EXTENSIONS
    | HTML_EXTENSIONS
    | TEXT_EXTENSIONS
    | IMAGE_EXTENSIONS
    | VIDEO_EXTENSIONS
)

_HTML_SCRIPT_STYLE_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_MULTI_SPACE_RE = re.compile(r"[ \t\r\f\v]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")


@dataclass(frozen=True)
class ExtractedDocument:
    text: str
    page_count: int | None
    title_hint: str
    file_type: str


def normalize_whitespace(text: str) -> str:
    text = text.replace("\x00", " ")
    text = _MULTI_SPACE_RE.sub(" ", text)
    lines = [line.strip() for line in text.splitlines()]
    joined = "\n".join(line for line in lines if line)
    return _MULTI_NEWLINE_RE.sub("\n\n", joined)[:MAX_TEXT_CHARS]


def _strip_html(raw_html: str) -> str:
    cleaned = _HTML_SCRIPT_STYLE_RE.sub(" ", raw_html)
    cleaned = _HTML_TAG_RE.sub(" ", cleaned)
    return html.unescape(cleaned)


def _extract_pdf(path: Path) -> ExtractedDocument:
    import pypdfium2 as pdfium

    try:
        doc = pdfium.PdfDocument(str(path))
    except Exception as exc:
        if "password" in str(exc).lower() or "crypt" in str(exc).lower():
            return ExtractedDocument(
                text="",
                page_count=None,
                title_hint="Password-protected PDF",
                file_type="PDF",
            )
        raise
    try:
        total_pages = len(doc)
        meta = doc.get_metadata_dict(skip_empty=True)
        title_hint = str(meta.get("Title", "") or "").strip()

        chunks: list[str] = []
        collected = 0
        for idx in range(min(total_pages, MAX_PDF_PAGES)):
            page = doc[idx]
            textpage = page.get_textpage()
            try:
                page_text = textpage.get_text_range() or ""
            finally:
                textpage.close()
                page.close()
            if page_text.strip():
                chunks.append(page_text)
                collected += len(page_text)
            if collected >= MAX_TEXT_CHARS:
                break

        return ExtractedDocument(
            text=normalize_whitespace("\n".join(chunks)),
            page_count=total_pages,
            title_hint=title_hint,
            file_type="PDF",
        )
    finally:
        doc.close()


def _extract_docx(path: Path) -> ExtractedDocument:
    paragraphs: list[str] = []
    with zipfile.ZipFile(path, "r") as zf:
        if "word/document.xml" in zf.namelist():
            root = ET.fromstring(_read_zip_entry_safe(zf, "word/document.xml"))
            for elem in root.iter():
                if elem.tag.endswith("}p"):
                    texts = [
                        node.text for node in elem.iter()
                        if node.tag.endswith("}t") and node.text
                    ]
                    if texts:
                        paragraphs.append("".join(texts))
    return ExtractedDocument(
        text=normalize_whitespace("\n".join(paragraphs)),
        page_count=None,
        title_hint="",
        file_type="DOCX",
    )


def _extract_pptx(path: Path) -> ExtractedDocument:
    slides: list[str] = []
    with zipfile.ZipFile(path, "r") as zf:
        slide_names = sorted(
            n for n in zf.namelist()
            if re.match(r"^ppt/slides/slide\d+\.xml$", n)
        )
        for slide_name in slide_names[:200]:
            root = ET.fromstring(_read_zip_entry_safe(zf, slide_name))
            texts = [
                node.text.strip()
                for node in root.iter()
                if node.tag.endswith("}t") and node.text and node.text.strip()
            ]
            if texts:
                slides.append(" ".join(texts))
    return ExtractedDocument(
        text=normalize_whitespace("\n".join(slides)),
        page_count=len(slides) or None,
        title_hint="",
        file_type="PPTX",
    )


def _extract_epub(path: Path) -> ExtractedDocument:
    chapters: list[str] = []
    with zipfile.ZipFile(path, "r") as zf:
        html_files = sorted(
            n for n in zf.namelist()
            if n.lower().endswith((".xhtml", ".html", ".htm"))
        )
        collected = 0
        for name in html_files:
            raw = _read_zip_entry_safe(zf, name).decode("utf-8", errors="ignore")
            plain = _strip_html(raw)
            if plain.strip():
                chapters.append(plain)
                collected += len(plain)
            if collected >= MAX_TEXT_CHARS:
                break
    return ExtractedDocument(
        text=normalize_whitespace("\n".join(chapters)),
        page_count=None,
        title_hint="",
        file_type="EPUB",
    )


def _extract_xlsx(path: Path) -> ExtractedDocument:
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        chunks: list[str] = []
        collected = 0
        for sheet_name in wb.sheetnames[:MAX_XLSX_SHEETS]:
            ws = wb[sheet_name]
            chunks.append(f"[Sheet: {sheet_name}]")
            for row_idx, row in enumerate(ws.iter_rows(values_only=True)):
                if row_idx >= MAX_XLSX_ROWS_PER_SHEET:
                    break
                cells = [str(v).strip() for v in row if v is not None and str(v).strip()]
                if cells:
                    line = " | ".join(cells)
                    chunks.append(line)
                    collected += len(line)
                if collected >= MAX_TEXT_CHARS:
                    break
            if collected >= MAX_TEXT_CHARS:
                break
        return ExtractedDocument(
            text=normalize_whitespace("\n".join(chunks)),
            page_count=len(wb.sheetnames),
            title_hint="",
            file_type=path.suffix.lstrip(".").upper(),
        )
    finally:
        wb.close()


def _extract_html(path: Path) -> ExtractedDocument:
    raw = path.read_bytes()[: MAX_TEXT_CHARS * 2].decode("utf-8", errors="ignore")
    title_match = re.search(r"<title[^>]*>(.*?)</title>", raw, re.IGNORECASE | re.DOTALL)
    title_hint = html.unescape(title_match.group(1)).strip() if title_match else ""
    return ExtractedDocument(
        text=normalize_whitespace(_strip_html(raw)),
        page_count=None,
        title_hint=title_hint,
        file_type="HTML",
    )


def _extract_text(path: Path) -> ExtractedDocument:
    raw_bytes = path.read_bytes()[:MAX_TEXT_CHARS]
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        text = raw_bytes.decode("latin-1", errors="ignore")
    return ExtractedDocument(
        text=normalize_whitespace(text),
        page_count=None,
        title_hint="",
        file_type=path.suffix.lstrip(".").upper() or "TXT",
    )


def _extract_image(path: Path) -> ExtractedDocument:
    ext = path.suffix.lstrip(".").upper() or "IMAGE"
    parts: list[str] = []
    try:
        from PIL import ExifTags, Image

        with Image.open(path) as im:
            w, h = im.size
            fmt = (im.format or ext).upper()
            parts.append(f"{fmt} image ({w}x{h})")
            exif = getattr(im, "getexif", lambda: None)()
            if exif:
                for tag_id, val in exif.items():
                    tname = ExifTags.TAGS.get(tag_id, "")
                    if tname in {"Make", "Model", "DateTimeOriginal", "ImageDescription"} and str(val).strip():
                        parts.append(f"{tname}: {str(val).strip()[:80]}")
    except Exception:
        parts.append(f"{ext} image file")
    return ExtractedDocument(
        text=normalize_whitespace(" | ".join(parts)),
        page_count=None,
        title_hint="",
        file_type=ext,
    )


def _extract_video(path: Path) -> ExtractedDocument:
    from doc_finder.media_preview import probe_video_metadata

    ext = path.suffix.lstrip(".").upper() or "VIDEO"
    dur_str, res_str, _ = probe_video_metadata(path)
    meta_bits = []
    if dur_str:
        meta_bits.append(f"Duration: {dur_str}")
    if res_str:
        meta_bits.append(f"Resolution: {res_str}")
    header = f"[Meta] {' | '.join(meta_bits)}\n" if meta_bits else ""
    summary = " ".join(p for p in (f"{ext} video", f"({res_str})" if res_str else "", dur_str) if p)
    return ExtractedDocument(
        text=normalize_whitespace(f"{header}{summary}"),
        page_count=None,
        title_hint="",
        file_type=ext,
    )


_EXTRACTORS: dict[str, Callable[[Path], ExtractedDocument]] = {
    ".pdf": _extract_pdf,
    ".docx": _extract_docx,
    ".pptx": _extract_pptx,
    ".epub": _extract_epub,
    ".xlsx": _extract_xlsx,
    ".xlsm": _extract_xlsx,
    **{ext: _extract_html for ext in HTML_EXTENSIONS},
    **{ext: _extract_text for ext in TEXT_EXTENSIONS},
    **{ext: _extract_image for ext in IMAGE_EXTENSIONS},
    **{ext: _extract_video for ext in VIDEO_EXTENSIONS},
}


def is_supported_file(path: Path) -> bool:
    return path.suffix.lower() in SUPPORTED_EXTENSIONS


def extract_document(path: Path) -> ExtractedDocument:
    """Extract normalized text and metadata from a supported document."""
    ext = path.suffix.lower()
    extractor = _EXTRACTORS.get(ext)
    if extractor is None:
        raise ValueError(f"Unsupported extension: {ext}")
    return extractor(path)
