"""Extract titles, descriptions, metadata, and transcripts from YouTube, Instagram, LinkedIn, Threads, and web links."""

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
from datetime import datetime
from pathlib import Path

from doc_finder.extractor import ExtractedDocument, normalize_whitespace
from doc_finder.summarizer import build_description, extract_keywords


_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_META_TAG_RE = re.compile(r"<meta\s+([^>]*?)>", re.IGNORECASE | re.DOTALL)
_META_ATTR_RE = re.compile(
    r"""([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)')""",
    re.DOTALL,
)
_JSON_LD_RE = re.compile(
    r'<script[^>]+type\s*=\s*["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
_PARAGRAPH_RE = re.compile(r"<(?:p|article)\b[^>]*>(.*?)</(?:p|article)>", re.IGNORECASE | re.DOTALL)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_LOGIN_WALL_MARKERS = (
    "login • instagram",
    "log in to instagram",
    "sign in | linkedin",
    "linkedin login",
    "join linkedin",
    "authwall",
)
_BOILERPLATE_DESCRIPTIONS = (
    "enjoy the videos and music you love, upload original content, and share it all with friends, family, and the world on youtube",
)
_GENERIC_PLATFORM_TITLES = {
    "",
    "instagram",
    "instagram reel",
    "instagram post",
    "youtube",
    "linkedin",
    "threads",
    "x",
    "twitter",
    "web",
}
_IG_DESC_RE = re.compile(
    r"^\s*([\d,.]+[KkMm]?)\s+likes?,\s*([\d,.]+[KkMm]?)\s+comments?\s*-\s*([A-Za-z0-9_.]+)\s+on\s+([A-Za-z]+\s+\d{1,2},\s+\d{4})\s*:\s*[\"“](.*)[\"”]\.?\s*$",
    re.DOTALL,
)
_IG_SHORTCODE_RE = re.compile(r"/(?:reel|reels|p|tv)/([A-Za-z0-9_-]{5,})")
_TRACKING_PARAMS = {
    "si", "igsh", "igshid", "utm_source", "utm_medium", "utm_campaign",
    "utm_term", "utm_content", "fbclid", "rcm", "ref", "feature", "jplx", "cnvx", "evlk", "xmt", "slof", "source_surface",
}
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
# Lightweight HTTP client UA lets Meta/Instagram/Threads return public SSR OpenGraph tags
# instead of client-only SPA bundles without touching private endpoints.
_PREVIEW_USER_AGENT = "curl/8.5.0"
_FB_PREVIEW_USER_AGENT = "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)"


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


def _http_get(url: str, timeout: float = 8.0, *, user_agent: str = _USER_AGENT) -> str:
    validate_public_http_url(url)
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read(1_400_000)
        charset = resp.headers.get_content_charset() or "utf-8"
        return raw.decode(charset, errors="ignore")


def _extract_meta_tags(raw_html: str) -> dict[str, str]:
    tags: dict[str, str] = {}
    for m in _META_TAG_RE.finditer(raw_html):
        attrs: dict[str, str] = {}
        for am in _META_ATTR_RE.finditer(m.group(1)):
            aname = am.group(1).strip().lower()
            aval = am.group(2) if am.group(2) is not None else (am.group(3) or "")
            attrs[aname] = aval
        key = (attrs.get("property") or attrs.get("name") or "").strip().lower()
        val = html.unescape(attrs.get("content", "").strip())
        if key and val and key not in tags:
            tags[key] = val
    title_match = _TITLE_RE.search(raw_html)
    if title_match:
        tags.setdefault("html_title", html.unescape(title_match.group(1)).strip())
    return tags


def _is_login_wall(text: str) -> bool:
    lower = (text or "").strip().lower()
    if any(marker in lower for marker in _LOGIN_WALL_MARKERS):
        return True
    return False


def _is_generic_title(text: str) -> bool:
    return (text or "").strip().lower() in _GENERIC_PLATFORM_TITLES


def _extract_json_object_after(raw_html: str, marker: str) -> dict | None:
    """Safely decode the balanced JSON object following a JS variable marker."""
    idx = raw_html.find(marker)
    if idx == -1:
        return None
    brace_start = raw_html.find("{", idx)
    if brace_start == -1:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(raw_html[brace_start:])
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _parse_caption_xml_or_json(payload: str) -> str:
    stripped = (payload or "").strip()
    if not stripped:
        return ""
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
            segs: list[str] = []
            for ev in data.get("events", []):
                for seg in ev.get("segs", []):
                    t = str(seg.get("utf8", "")).strip()
                    if t and t != "\n":
                        segs.append(t)
            return normalize_whitespace(" ".join(segs))
        except Exception:
            return ""
    try:
        root = ET.fromstring(stripped)
        lines = [html.unescape("".join(node.itertext())).strip() for node in root.findall(".//text")]
        return normalize_whitespace(" ".join(line for line in lines if line))
    except Exception:
        return ""


def _extract_youtube_captions(page_html: str, *, player_obj: dict | None = None, timeout: float = 8.0) -> str:
    """Pull public caption track text from YouTube watch/shorts HTML when available."""
    tracks: list[dict] = []
    if player_obj:
        tracks = (
            player_obj.get("captions", {})
            .get("playerCaptionsTracklistRenderer", {})
            .get("captionTracks", [])
            or []
        )
    if not tracks:
        idx = page_html.find('"captionTracks"')
        if idx != -1:
            arr_start = page_html.find("[", idx)
            if arr_start != -1:
                try:
                    parsed_tracks, _ = json.JSONDecoder().raw_decode(page_html[arr_start:])
                    if isinstance(parsed_tracks, list):
                        tracks = parsed_tracks
                except Exception:
                    tracks = []
    if not tracks:
        return ""

    chosen = next(
        (t for t in tracks if str(t.get("languageCode", "")).startswith("en")),
        tracks[0],
    )
    base_url = str(chosen.get("baseUrl") or "").strip()
    if not base_url:
        return ""

    for candidate_url in (base_url, f"{base_url}&fmt=json3"):
        try:
            cap_body = _http_get(candidate_url, timeout=timeout)
            parsed = _parse_caption_xml_or_json(cap_body)
            if parsed:
                return parsed
        except Exception:
            continue
    return ""


def _extract_youtube_video_id(url: str) -> str:
    m = re.search(r"(?:v=|shorts/|youtu\.be/|embed/)([A-Za-z0-9_-]{11})", url)
    return m.group(1) if m else ""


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


def _extract_json_ld_objects(raw_html: str) -> list[dict]:
    items: list[dict] = []
    for match in _JSON_LD_RE.finditer(raw_html):
        raw_json = html.unescape(match.group(1)).strip()
        if not raw_json:
            continue
        try:
            parsed = json.loads(raw_json)
        except Exception:
            continue
        if isinstance(parsed, dict):
            if isinstance(parsed.get("@graph"), list):
                items.extend(node for node in parsed["@graph"] if isinstance(node, dict))
            else:
                items.append(parsed)
        elif isinstance(parsed, list):
            items.extend(node for node in parsed if isinstance(node, dict))
    return items


def _clean_caption_headline(text: str, *, max_len: int = 105) -> str:
    """Choose a concise human-readable headline line from a social caption."""
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in (text or "").splitlines()]
    useful: list[str] = []
    for ln in lines:
        if not ln:
            continue
        no_tags = re.sub(r"#\w+", "", ln).strip()
        if len(no_tags) < 6:
            continue
        useful.append(no_tags)
    if not useful:
        return ""
    chosen = useful[0]
    # Skip Instagram engagement-bait lead-ins ("Comment X and I'll send...") when a better line follows
    if len(useful) >= 2 and re.match(r"^(?:comment|reply|dm|drop|type)\s+[A-Z0-9\"']+", chosen, re.IGNORECASE) and len(useful[1]) >= 16:
        chosen = useful[1]
    if len(chosen) > max_len:
        chosen = chosen[: max_len - 1].rstrip() + "…"
    return chosen


def _normalize_date_display(raw_date: str) -> str:
    val = (raw_date or "").strip()
    if not val:
        return ""
    if re.match(r"^\d{4}-\d{2}-\d{2}", val):
        return val[:10]
    for fmt in ("%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(val, fmt).strftime("%b %d, %Y")
        except ValueError:
            continue
    return val[:32]


def _format_duration_seconds(seconds_raw: str | int | float) -> str:
    try:
        total = max(0, int(float(seconds_raw)))
    except (ValueError, TypeError):
        return ""
    if total <= 0:
        return ""
    mins, secs = divmod(total, 60)
    hrs, mins = divmod(mins, 60)
    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def _format_iso_duration(iso_val: str) -> str:
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", (iso_val or "").strip(), re.IGNORECASE)
    if not m:
        return ""
    hrs = int(m.group(1) or 0)
    mins = int(m.group(2) or 0)
    secs = int(m.group(3) or 0)
    return _format_duration_seconds(hrs * 3600 + mins * 60 + secs)


def _format_compact_count(raw: str | int) -> str:
    text = str(raw).strip()
    if not text:
        return ""
    digits_only = text.replace(",", "")
    if digits_only.isdigit():
        num = int(digits_only)
        if num >= 1_000_000:
            return f"{num / 1_000_000:.1f}M"
        if num >= 1_000:
            return f"{num / 1_000:.1f}K"
        return str(num)
    return text


def _extract_readable_paragraphs(raw_html: str, *, limit: int = 1800) -> str:
    chunks: list[str] = []
    total = 0
    for m in _PARAGRAPH_RE.finditer(raw_html):
        plain = html.unescape(_TAG_STRIP_RE.sub(" ", m.group(1)))
        plain = re.sub(r"\s+", " ", plain).strip()
        if len(plain) < 35:
            continue
        chunks.append(plain)
        total += len(plain)
        if total >= limit:
            break
    return "\n\n".join(chunks)[:limit]


def summarize_link_payload(
    *,
    url: str,
    platform: str,
    title: str,
    author: str,
    body_text: str,
    shared_note: str,
    fetch_note: str,
    extra_keywords: list[str] | None = None,
) -> ExtractedLink:
    """Build final description and keywords for a saved link using doc_finder's summarizer."""
    safe_title = "" if (_is_login_wall(title) or _is_generic_title(title)) else title.strip()
    safe_body = "" if (_is_login_wall(body_text) or _is_generic_title(body_text)) else body_text.strip()
    safe_note = shared_note.strip()

    combined_parts = [p for p in (safe_title, safe_note, safe_body) if p]
    combined_text = normalize_whitespace("\n\n".join(combined_parts))

    clean_for_summary = re.sub(r"(?im)^Transcript:\s*", "", safe_body).strip()
    summary_parts = [p for p in (safe_note, clean_for_summary or safe_title) if p]
    summary_input = normalize_whitespace("\n\n".join(summary_parts))

    pseudo_path = Path(f"{safe_title or _slug_hint_from_url(url) or platform}.txt")
    pseudo_doc = ExtractedDocument(
        text=summary_input or combined_text,
        page_count=None,
        title_hint="",
        file_type=platform.upper(),
    )

    if summary_input or combined_text:
        desc_body = build_description(pseudo_path, pseudo_doc)
        if safe_title and safe_title[:32].lower() not in desc_body.lower():
            description = f"{safe_title} — {desc_body}"
        else:
            description = desc_body
    else:
        slug = _slug_hint_from_url(url)
        description = (
            f"{platform} link ({slug}) — add a quick takeaway or refresh later."
            if slug
            else f"{platform} link saved — click Edit to add summary or topics."
        )

    kw_tokens: list[str] = [platform.lower()]
    if extra_keywords:
        for kw in extra_keywords:
            cleaned = kw.strip().lstrip("#").lower()
            if cleaned and cleaned not in kw_tokens:
                kw_tokens.append(cleaned)
    kw_doc = ExtractedDocument(
        text=normalize_whitespace(" ".join(p for p in (safe_title, safe_note, clean_for_summary) if p)),
        page_count=None,
        title_hint=safe_title,
        file_type=platform.upper(),
    )
    extracted_kw = extract_keywords(pseudo_path, kw_doc, limit=12)
    for kw in extracted_kw.split(","):
        cleaned = kw.strip().lower()
        if cleaned and cleaned not in kw_tokens:
            kw_tokens.append(cleaned)
    keywords = ", ".join(kw_tokens[:14])

    clean_title = safe_title or (_slug_hint_from_url(url) or f"{platform} Saved Item")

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


def _extract_instagram_page(
    url: str,
    *,
    timeout: float = 8.0,
) -> tuple[str, str, str, list[str], list[str], str]:
    """Fetch public Instagram Reel/Post SSR metadata (caption, author, likes, comments, date, keywords)."""
    html_body = ""
    tags: dict[str, str] = {}
    for ua in (_PREVIEW_USER_AGENT, _FB_PREVIEW_USER_AGENT):
        try:
            candidate = _http_get(url, timeout=timeout, user_agent=ua)
            cand_tags = _extract_meta_tags(candidate)
            if cand_tags.get("og:description") or (
                cand_tags.get("og:title") and not _is_generic_title(cand_tags.get("og:title", "")) and not _is_login_wall(cand_tags.get("og:title", ""))
            ):
                html_body = candidate
                tags = cand_tags
                break
        except Exception:
            continue

    # Fallback: try clean shortcode URL without tracking params if initial URL failed
    if not html_body:
        sc_m = _IG_SHORTCODE_RE.search(url)
        if sc_m:
            kind = "reel" if "/reel" in url.lower() else "p"
            clean_sc_url = f"https://www.instagram.com/{kind}/{sc_m.group(1)}/"
            if clean_sc_url.rstrip("/") != url.rstrip("/"):
                try:
                    html_body = _http_get(clean_sc_url, timeout=timeout, user_agent=_PREVIEW_USER_AGENT)
                    tags = _extract_meta_tags(html_body)
                except Exception:
                    pass

    if not html_body:
        return "", "", "", [], [], "Could not reach Instagram public preview — saved URL + note"

    og_desc = tags.get("og:description") or tags.get("description") or ""
    og_title = tags.get("og:title") or ""
    tw_title = tags.get("twitter:title") or ""

    author = ""
    likes = ""
    comments = ""
    pub_date = ""
    caption = ""

    # Parse display author & handle from twitter:title ("Quentin | AI & Marketing (@quentin_aimarketing) • Instagram reel")
    tw_m = re.match(r"^(.*?)\s*\(@([A-Za-z0-9_.]+)\)\s*[•·]", tw_title)
    if tw_m:
        disp = tw_m.group(1).strip()
        handle = f"@{tw_m.group(2).strip()}"
        author = f"{disp} ({handle})" if disp else handle

    # Parse structured og:description ("2,203 likes, 3,473 comments - handle on December 4, 2026: \"caption\"")
    ig_m = _IG_DESC_RE.match(og_desc)
    if ig_m:
        likes = _format_compact_count(ig_m.group(1))
        comments = _format_compact_count(ig_m.group(2))
        handle = f"@{ig_m.group(3).strip()}"
        if not author:
            author = handle
        elif handle.lower() not in author.lower():
            author = f"{author} ({handle})"
        pub_date = _normalize_date_display(ig_m.group(4))
        caption = ig_m.group(5).strip()
    elif og_desc and not _is_login_wall(og_desc):
        caption = og_desc.strip()
        likes_m = re.search(r"([\d,.]+[KkMm]?)\s+likes?", og_desc, re.IGNORECASE)
        comments_m = re.search(r"([\d,.]+[KkMm]?)\s+comments?", og_desc, re.IGNORECASE)
        if likes_m:
            likes = _format_compact_count(likes_m.group(1))
        if comments_m:
            comments = _format_compact_count(comments_m.group(1))

    # Extract caption fallback from og:title ("Name on Instagram: \"caption\"")
    if not caption and og_title and not _is_login_wall(og_title):
        title_cap_m = re.match(r"^.*?\s+on Instagram:\s*[\"“](.*)[\"”]\.?\s*$", og_title, re.DOTALL)
        if title_cap_m:
            caption = title_cap_m.group(1).strip()

    if not author:
        author = _extract_creator_handle(url, "Instagram")

    # Fallback taken_at timestamp & counts from SSR JSON if missing from og:description
    if not pub_date:
        ts_m = re.search(r'"taken_at":(\d{9,11})', html_body)
        if ts_m:
            try:
                pub_date = datetime.fromtimestamp(int(ts_m.group(1))).strftime("%b %d, %Y")
            except Exception:
                pass
    if not likes:
        lk_m = re.search(r'"like_count":(\d+)', html_body)
        if lk_m:
            likes = _format_compact_count(lk_m.group(1))
    if not comments:
        cm_m = re.search(r'"comment_count":(\d+)', html_body)
        if cm_m:
            comments = _format_compact_count(cm_m.group(1))

    # Also check legacy embed captioned page if caption is still empty
    if not caption:
        sc_m = _IG_SHORTCODE_RE.search(url)
        if sc_m:
            try:
                emb_html = _http_get(
                    f"https://www.instagram.com/reel/{sc_m.group(1)}/embed/captioned/",
                    timeout=timeout,
                    user_agent=_PREVIEW_USER_AGENT,
                )
                cap_div = re.search(r'class="Caption"[^>]*>(.*?)</div>', emb_html, re.DOTALL)
                if cap_div:
                    caption = html.unescape(_TAG_STRIP_RE.sub(" ", cap_div.group(1))).strip()
                user_m = re.search(r'CaptionUsername[^>]*>([^<]+)<', emb_html)
                if user_m and not author:
                    author = "@" + user_m.group(1).strip().lstrip("@")
            except Exception:
                pass

    # Build clean title from caption headline (never bare "Instagram")
    title = _clean_caption_headline(caption)
    if not title and og_title and not _is_generic_title(og_title) and not _is_login_wall(og_title):
        stripped_og = re.sub(r"^.*?\s+on Instagram:\s*[\"“]?", "", og_title).rstrip('"” ')
        title = _clean_caption_headline(stripped_og)

    # Extra semantic keywords from Instagram <meta name="keywords"> + #hashtags
    extra_kws: list[str] = []
    meta_kw = tags.get("keywords", "")
    if meta_kw:
        extra_kws.extend(k.strip() for k in meta_kw.split(",") if k.strip())
    if caption:
        extra_kws.extend(re.findall(r"#([A-Za-z0-9_]{2,32})", caption))

    meta_parts: list[str] = []
    if pub_date:
        meta_parts.append(f"Date: {pub_date}")
    if author:
        meta_parts.append(f"Username: {author}")
    if likes:
        meta_parts.append(f"Likes: {likes}")
    if comments:
        meta_parts.append(f"Comments: {comments}")
    thumb = (tags.get("og:image") or tags.get("twitter:image") or "").strip()
    if thumb:
        meta_parts.append(f"Thumbnail: {thumb}")

    body = f"Transcript:\n{caption}" if caption else ""
    note = "Fetched public Instagram caption & engagement" if caption else "Limited Instagram preview (login-gated or unavailable)"
    return title, author, body, meta_parts, extra_kws, note


def _extract_rich_page_metadata(url: str, platform: str, page_html: str, tags: dict[str, str], author: str, ld_items: list[dict] | None = None) -> list[str]:
    meta_parts: list[str] = []
    duration = ""
    sec_m = re.search(r'"lengthSeconds"\s*:\s*"?(\d+)"?', page_html)
    if sec_m:
        duration = _format_duration_seconds(sec_m.group(1))
    elif tags.get("video:duration"):
        duration = _format_duration_seconds(tags["video:duration"])
    else:
        iso_m = re.search(r'"duration"\s*:\s*"(PT[^"]+)"', page_html)
        if iso_m:
            duration = _format_iso_duration(iso_m.group(1))
    if duration:
        meta_parts.append(f"Duration: {duration}")

    raw_date = ""
    for ld in ld_items or ():
        if ld.get("datePublished"):
            raw_date = str(ld["datePublished"])
            break
    if not raw_date:
        up_m = re.search(r'"uploadDate"\s*:\s*"([^"]+)"', page_html) or re.search(r'"publishDate"\s*:\s*"([^"]+)"', page_html)
        raw_date = tags.get("article:published_time") or tags.get("og:updated_time") or (up_m.group(1) if up_m else "")
    if raw_date:
        meta_parts.append(f"Date: {_normalize_date_display(raw_date)}")

    if author:
        meta_parts.append(f"Username: {author}")

    likes_val = ""
    comments_val = ""
    for ld in ld_items or ():
        stats = ld.get("interactionStatistic")
        stat_list = stats if isinstance(stats, list) else ([stats] if isinstance(stats, dict) else [])
        for st in stat_list:
            if not isinstance(st, dict):
                continue
            itype = str(st.get("interactionType", "")).lower()
            cnt = st.get("userInteractionCount")
            if cnt is None:
                continue
            if "like" in itype and not likes_val:
                likes_val = _format_compact_count(cnt)
            elif "comment" in itype and not comments_val:
                comments_val = _format_compact_count(cnt)
        if ld.get("commentCount") is not None and not comments_val:
            comments_val = _format_compact_count(ld["commentCount"])

    if not likes_val:
        likes_m = re.search(r'"likeCount"\s*:\s*(\d+)', page_html) or re.search(r'([\d,.]+[KkMm]?)\s+likes?', tags.get("og:description", ""), re.IGNORECASE)
        if likes_m:
            likes_val = _format_compact_count(likes_m.group(1))
    if not comments_val:
        comments_m = re.search(r'"commentCount"\s*:\s*(\d+)', page_html) or re.search(r'([\d,.]+[KkMm]?)\s+comments?', tags.get("og:description", ""), re.IGNORECASE)
        if comments_m:
            comments_val = _format_compact_count(comments_m.group(1))
    views_m = re.search(r'"viewCount"\s*:\s*"?(\d+)"?', page_html)

    if likes_val:
        meta_parts.append(f"Likes: {likes_val}")
    if comments_val:
        meta_parts.append(f"Comments: {comments_val}")
    if views_m and not likes_val:
        meta_parts.append(f"Views: {_format_compact_count(views_m.group(1))}")

    thumb = (tags.get("og:image") or tags.get("twitter:image") or "").strip()
    if not thumb and platform == "YouTube":
        vid = _extract_youtube_video_id(url)
        if vid:
            thumb = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
    if thumb:
        meta_parts.append(f"Thumbnail: {thumb}")
    return meta_parts


def extract_link_info(raw_input: str, *, user_note: str = "", timeout: float = 8.0) -> ExtractedLink:
    """Fetch public metadata/transcript for a YouTube, Instagram, LinkedIn, Threads, or Web URL."""
    url, inline_note = parse_shared_input(raw_input)
    if not url:
        raise ValueError("Please enter a valid http:// or https:// link.")

    combined_note = " ".join(p for p in (inline_note, user_note.strip()) if p).strip()
    platform = detect_platform(url)
    author = _extract_creator_handle(url, platform)
    title = ""
    body_parts: list[str] = []
    meta_parts: list[str] = []
    extra_keywords: list[str] = []
    fetch_note = "Fetched public preview"

    if platform == "Instagram":
        ig_title, ig_author, ig_body, ig_meta, ig_kws, ig_note = _extract_instagram_page(url, timeout=timeout)
        title = ig_title
        if ig_author:
            author = ig_author
        if ig_body:
            body_parts.append(ig_body)
        meta_parts = ig_meta
        extra_keywords = ig_kws
        fetch_note = ig_note

    elif platform == "YouTube":
        try:
            oembed_url = "https://www.youtube.com/oembed?" + urllib.parse.urlencode({"url": url, "format": "json"})
            oembed_data = json.loads(_http_get(oembed_url, timeout=timeout))
            title = str(oembed_data.get("title", "") or "").strip()
            author = str(oembed_data.get("author_name", "") or author).strip()
        except Exception:
            pass

        try:
            vid = _extract_youtube_video_id(url)
            fetch_url = f"https://www.youtube.com/watch?v={vid}" if vid else url
            page_html = _http_get(fetch_url, timeout=timeout)
            tags = _extract_meta_tags(page_html)
            player_obj = _extract_json_object_after(page_html, "ytInitialPlayerResponse")
            vd = (player_obj or {}).get("videoDetails", {}) if isinstance(player_obj, dict) else {}

            if not title:
                title = str(vd.get("title") or tags.get("og:title") or tags.get("html_title") or "").strip()
            if not author or author.startswith("@"):
                author = str(vd.get("author") or author or "").strip()
            if isinstance(vd.get("keywords"), list):
                extra_keywords.extend(str(k) for k in vd["keywords"][:8])

            meta_parts = _extract_rich_page_metadata(url, platform, page_html, tags, author)
            short_desc = str(vd.get("shortDescription") or "").strip()
            raw_meta_desc = (tags.get("og:description") or tags.get("description") or "").strip()
            if any(b in raw_meta_desc.lower() for b in _BOILERPLATE_DESCRIPTIONS):
                raw_meta_desc = ""
            desc = short_desc or raw_meta_desc
            if desc:
                body_parts.append(desc)

            captions = _extract_youtube_captions(page_html, player_obj=player_obj, timeout=timeout)
            if captions:
                body_parts.append("Transcript:\n" + captions)
                fetch_note = "Fetched YouTube metadata & transcript"
            elif desc:
                fetch_note = "Fetched YouTube title, description & stats"
        except Exception as exc:
            fetch_note = f"Partial YouTube fetch ({exc})"

    else:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        is_threads = _host_matches(host, "threads.com") or _host_matches(host, "threads.net")
        ua = _PREVIEW_USER_AGENT if is_threads else _USER_AGENT
        try:
            page_html = _http_get(url, timeout=timeout, user_agent=ua)
            if is_threads:
                extra_keywords.append("threads")
            tags = _extract_meta_tags(page_html)
            ld_items = _extract_json_ld_objects(page_html)

            raw_title = tags.get("og:title") or tags.get("twitter:title") or tags.get("html_title") or ""
            raw_desc = tags.get("og:description") or tags.get("twitter:description") or tags.get("description") or ""

            ld_headline = ""
            ld_body = ""
            ld_author = ""
            for ld in ld_items:
                if not ld_headline and ld.get("headline"):
                    ld_headline = str(ld["headline"]).strip()
                if not ld_body and (ld.get("articleBody") or ld.get("text")):
                    ld_body = str(ld.get("articleBody") or ld.get("text") or "").strip()
                a_obj = ld.get("author")
                if not ld_author and isinstance(a_obj, dict) and a_obj.get("name"):
                    ld_author = str(a_obj["name"]).strip()

            if _is_login_wall(raw_title) and not ld_body:
                fetch_note = f"{platform} required login for full text — saved URL + your note"
            else:
                if is_threads and raw_desc and not _is_login_wall(raw_desc) and raw_title.lower().endswith("on threads"):
                    title = _clean_caption_headline(raw_desc) or raw_title
                elif raw_title and not _is_generic_title(raw_title) and not _is_login_wall(raw_title):
                    title = raw_title
                elif ld_headline:
                    title = ld_headline
                elif raw_desc and not _is_login_wall(raw_desc):
                    title = _clean_caption_headline(raw_desc)

                if ld_author:
                    author = ld_author
                elif is_threads and raw_title and "(@" in raw_title:
                    tw_m = re.match(r"^(.*?)\s*\(@([A-Za-z0-9_.]+)\)", raw_title)
                    if tw_m:
                        author = f"{tw_m.group(1).strip()} (@{tw_m.group(2).strip()})"

                meta_parts = _extract_rich_page_metadata(url, platform, page_html, tags, author, ld_items=ld_items)

                preferred_body = ld_body or raw_desc
                if not preferred_body and not is_threads and platform == "Web":
                    preferred_body = _extract_readable_paragraphs(page_html)
                if preferred_body and not _is_login_wall(preferred_body):
                    body_parts.append("Transcript:\n" + preferred_body if (platform == "LinkedIn" or is_threads) else preferred_body)
                if not title and not preferred_body:
                    fetch_note = f"Limited preview from {platform} — add a quick takeaway note"
        except Exception:
            fetch_note = f"Could not auto-read {platform} (login/network limit) — saved URL + your note"

    result = summarize_link_payload(
        url=url,
        platform=platform,
        title=title,
        author=author,
        body_text="\n\n".join(body_parts),
        shared_note=combined_note,
        fetch_note=fetch_note,
        extra_keywords=extra_keywords,
    )
    if meta_parts and result.content:
        rich_content = f"[Meta] {' | '.join(meta_parts)}\n{result.content}"
        return ExtractedLink(
            url=result.url,
            platform=result.platform,
            title=result.title,
            author=result.author,
            description=result.description,
            keywords=result.keywords,
            content=rich_content,
            fetch_note=result.fetch_note,
        )
    return result
