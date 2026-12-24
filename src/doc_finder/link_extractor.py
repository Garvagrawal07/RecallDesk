"""Extract titles, descriptions, and transcripts from YouTube, Instagram, LinkedIn, and web links."""

from __future__ import annotations

import html
import ipaddress
import json
import re
import socket
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from doc_finder.extractor import ExtractedDocument, normalize_whitespace
from doc_finder.summarizer import build_description, extract_keywords
from pathlib import Path


_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_META_RE = re.compile(
    r'<meta\s+[^>]*?(?:property|name)\s*=\s*["\']([^"\']+)["\'][^>]*?content\s*=\s*["\']([^"\']*)["\'][^>]*?>'
    r'|<meta\s+[^>]*?content\s*=\s*["\']([^"\']*)["\'][^>]*?(?:property|name)\s*=\s*["\']([^"\']+)["\'][^>]*?>',
    re.IGNORECASE | re.DOTALL,
)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_LOGIN_WALL_MARKERS = (
    "login • instagram",
    "log in to instagram",
    "sign in | linkedin",
    "linkedin login",
    "join linkedin",
    "authwall",
)
_TRACKING_PARAMS = {
    "si", "igsh", "igshid", "utm_source", "utm_medium", "utm_campaign",
    "utm_term", "utm_content", "fbclid", "rcm", "ref", "feature",
}
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


@dataclass(frozen=True)
class ExtractedLink:
    url: str
    platform: str
    title: str
    author: str
    description: str
    keywords: str
    content: str
    fetch_note: str


def parse_shared_input(raw_text: str) -> tuple[str, str]:
    """Extract the first URL and any surrounding shared caption/note text."""
    text = raw_text.strip()
    match = _URL_RE.search(text)
    if not match:
        return "", text
    url = match.group(0).rstrip(".,);]")
    remaining = (text[: match.start()] + " " + text[match.end() :]).strip()
    remaining = re.sub(r"\s+", " ", remaining)
    return normalize_url(url), remaining


def normalize_url(url: str) -> str:
    """Remove noisy share/tracking query params for clean deduplication."""
    parsed = urllib.parse.urlsplit(url.strip())
    if not parsed.scheme:
        return url.strip()
    query_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
    kept = [(k, v) for k, v in query_pairs if k.lower() not in _TRACKING_PARAMS]
    new_query = urllib.parse.urlencode(kept)
    clean_path = parsed.path.rstrip("/") or "/"
    return urllib.parse.urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), clean_path, new_query, ""))


def _host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def detect_platform(url: str) -> str:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if _host_matches(host, "youtube.com") or _host_matches(host, "youtu.be"):
        return "YouTube"
    if _host_matches(host, "instagram.com") or _host_matches(host, "instagr.am"):
        return "Instagram"
    if _host_matches(host, "linkedin.com") or _host_matches(host, "lnkd.in"):
        return "LinkedIn"
    return "Web"


def validate_public_http_url(url: str) -> None:
    """Reject non-HTTP(S) schemes and local/private/metadata network addresses (SSRF guard)."""
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError(f"Unsupported URL scheme: {parsed.scheme}")
    host = (parsed.hostname or "").strip().lower()
    if not host or host == "localhost" or host.endswith(".local"):
        raise ValueError("Localhost URLs are not permitted for remote fetching.")

    try:
        ip_obj = ipaddress.ip_address(host)
        ips = [ip_obj]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
            ips = [ipaddress.ip_address(info[4][0].split("%")[0]) for info in infos]
        except OSError:
            return  # Offline / DNS failure handled by urlopen caller

    for ip_addr in ips:
        if (
            ip_addr.is_private
            or ip_addr.is_loopback
            or ip_addr.is_link_local
            or ip_addr.is_multicast
            or ip_addr.is_reserved
            or ip_addr.is_unspecified
        ):
            raise ValueError(f"Blocked non-public network address: {ip_addr}")


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_public_http_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _http_get(url: str, timeout: float = 8.0) -> str:
    validate_public_http_url(url)
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read(1_200_000)
        charset = resp.headers.get_content_charset() or "utf-8"
        return raw.decode(charset, errors="ignore")


def _extract_meta_tags(raw_html: str) -> dict[str, str]:
    tags: dict[str, str] = {}
    for m in _META_RE.finditer(raw_html):
        key = (m.group(1) or m.group(4) or "").strip().lower()
        val = html.unescape((m.group(2) or m.group(3) or "").strip())
        if key and val and key not in tags:
            tags[key] = val
    title_match = _TITLE_RE.search(raw_html)
    if title_match:
        tags.setdefault("html_title", html.unescape(title_match.group(1)).strip())
    return tags


def _is_login_wall(text: str) -> bool:
    lower = text.lower()
    return any(marker in lower for marker in _LOGIN_WALL_MARKERS)


def _extract_youtube_captions(page_html: str, timeout: float = 8.0) -> str:
    """Pull public caption track text from YouTube watch/shorts HTML when available."""
    match = re.search(r'"captionTracks":(\[.*?\])', page_html)
    if not match:
        return ""
    try:
        tracks = json.loads(match.group(1))
    except json.JSONDecodeError:
        return ""
    if not tracks:
        return ""

    # Prefer English track, else first available track
    chosen = next(
        (t for t in tracks if str(t.get("languageCode", "")).startswith("en")),
        tracks[0],
    )
    base_url = chosen.get("baseUrl")
    if not base_url:
        return ""

    try:
        xml_text = _http_get(base_url, timeout=timeout)
        root = ET.fromstring(xml_text)
        lines = [html.unescape("".join(node.itertext())).strip() for node in root.findall(".//text")]
        return normalize_whitespace(" ".join(line for line in lines if line))
    except Exception:
        return ""


def _slug_hint_from_url(url: str) -> str:
    """Extract readable words from URL paths (especially helpful for LinkedIn post slugs)."""
    path = urllib.parse.urlsplit(url).path
    segments = [seg for seg in path.split("/") if seg and seg not in {"reel", "reels", "p", "shorts", "posts", "feed", "update", "watch"}]
    words: list[str] = []
    for seg in segments:
        cleaned = re.sub(r"activity-\d+.*$", "", seg)
        cleaned = re.sub(r"[-_]+", " ", cleaned).strip()
        if cleaned and not cleaned.isdigit() and len(cleaned) > 2:
            words.append(cleaned)
    return " | ".join(words[:3])


def _extract_creator_handle(url: str, platform: str) -> str:
    parts = [p for p in urllib.parse.urlsplit(url).path.split("/") if p]
    if platform == "YouTube" and parts and parts[0].startswith("@"):
        return parts[0]
    if platform == "Instagram" and len(parts) >= 2 and parts[0] not in {"reel", "reels", "p", "tv"}:
        return f"@{parts[0]}"
    if platform == "LinkedIn" and len(parts) >= 2 and parts[0] in {"in", "posts"}:
        return parts[1].split("_")[0].replace("-", " ").title()
    return ""


def summarize_link_payload(
    *,
    url: str,
    platform: str,
    title: str,
    author: str,
    body_text: str,
    shared_note: str,
    fetch_note: str,
) -> ExtractedLink:
    """Build final description and keywords for a saved link using doc_finder's summarizer."""
    combined_parts = [p for p in (title, shared_note, body_text) if p and not _is_login_wall(p)]
    combined_text = normalize_whitespace("\n\n".join(combined_parts))

    pseudo_path = Path(f"{title or _slug_hint_from_url(url) or platform}.txt")
    pseudo_doc = ExtractedDocument(
        text=combined_text,
        page_count=None,
        title_hint=title,
        file_type=platform.upper(),
    )

    if combined_text:
        description = build_description(pseudo_path, pseudo_doc)
    else:
        slug = _slug_hint_from_url(url)
        description = (
            f"{platform} link ({slug}) — click Edit to add notes."
            if slug
            else f"{platform} link saved — click Edit to add summary or topics."
        )

    keywords = extract_keywords(pseudo_path, pseudo_doc, limit=12)
    if platform.lower() not in keywords.lower():
        keywords = f"{platform.lower()}, {keywords}".strip(", ")

    clean_title = title.strip() if title and not _is_login_wall(title) else (_slug_hint_from_url(url) or f"{platform} Saved Item")

    return ExtractedLink(
        url=url,
        platform=platform,
        title=clean_title[:200],
        author=author[:120],
        description=description,
        keywords=keywords,
        content=combined_text,
        fetch_note=fetch_note,
    )


def extract_link_info(raw_input: str, *, user_note: str = "", timeout: float = 8.0) -> ExtractedLink:
    """Fetch public metadata/transcript for a YouTube, Instagram, LinkedIn, or Web URL."""
    url, inline_note = parse_shared_input(raw_input)
    if not url:
        raise ValueError("Please enter a valid http:// or https:// link.")

    combined_note = " ".join(p for p in (inline_note, user_note.strip()) if p).strip()
    platform = detect_platform(url)
    author = _extract_creator_handle(url, platform)
    title = ""
    body_parts: list[str] = []
    fetch_note = "Fetched public preview"

    if platform == "YouTube":
        try:
            oembed_url = "https://www.youtube.com/oembed?" + urllib.parse.urlencode({"url": url, "format": "json"})
            oembed_data = json.loads(_http_get(oembed_url, timeout=timeout))
            title = str(oembed_data.get("title", "") or "").strip()
            author = str(oembed_data.get("author_name", "") or author).strip()
        except Exception:
            pass

        try:
            page_html = _http_get(url, timeout=timeout)
            tags = _extract_meta_tags(page_html)
            if not title:
                title = tags.get("og:title") or tags.get("html_title", "")
            desc = tags.get("og:description") or tags.get("description") or ""
            if desc:
                body_parts.append(desc)
            captions = _extract_youtube_captions(page_html, timeout=timeout)
            if captions:
                body_parts.append("Transcript:\n" + captions)
                fetch_note = "Fetched title & YouTube transcript"
        except Exception as exc:
            fetch_note = f"Partial YouTube fetch ({exc})"
    else:
        try:
            page_html = _http_get(url, timeout=timeout)
            tags = _extract_meta_tags(page_html)
            raw_title = tags.get("og:title") or tags.get("html_title", "")
            raw_desc = tags.get("og:description") or tags.get("description") or ""
            if _is_login_wall(raw_title) or _is_login_wall(raw_desc):
                fetch_note = f"{platform} required login for full text — saved URL + your note"
            else:
                title = raw_title
                if raw_desc:
                    body_parts.append(raw_desc)
                if not title and not raw_desc:
                    fetch_note = f"Limited preview from {platform} — add a quick takeaway note"
        except Exception:
            fetch_note = f"Could not auto-read {platform} (login/network limit) — saved URL + your note"

    return summarize_link_payload(
        url=url,
        platform=platform,
        title=title,
        author=author,
        body_text="\n\n".join(body_parts),
        shared_note=combined_note,
        fetch_note=fetch_note,
    )
