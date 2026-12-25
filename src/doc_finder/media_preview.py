"""Cached image, video frame, PDF cover, and saved-link thumbnail extraction & preview rendering."""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import threading
import urllib.request
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from PIL import Image, ImageDraw, ImageOps

from doc_finder.link_extractor import validate_public_http_url

if TYPE_CHECKING:
    from doc_finder.database import SearchResult


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".3gp"}

_PREVIEW_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_CACHE_LOCK = threading.Lock()
_THUMB_CACHE: OrderedDict[tuple[str, int, int, bool], Image.Image] = OrderedDict()
_MAX_CACHE_ITEMS = 96


@dataclass(frozen=True)
class PreviewPayload:
    kind: str  # "image" | "video" | "link" | "pdf" | "none"
    main_image: Image.Image | None
    storyboard: list[tuple[str, Image.Image]]
    subtitle: str


def is_image_ext(ext: str) -> bool:
    return (ext or "").strip().lower() in IMAGE_EXTENSIONS


def is_video_ext(ext: str) -> bool:
    return (ext or "").strip().lower() in VIDEO_EXTENSIONS


def is_video_source(ext: str, url: str = "", platform: str = "", content: str = "") -> bool:
    if is_video_ext(ext):
        return True
    plat = (platform or "").strip().lower()
    if plat == "youtube":
        return True
    if plat == "instagram" and "/reel" in (url or "").lower():
        return True
    if url and "Duration:" in (content or ""):
        return True
    return False


def _find_binary(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    if os.name == "nt":
        winget_glob = Path.home() / "AppData" / "Local" / "Microsoft" / "WinGet" / "Packages"
        for root in (
            Path(r"C:\ProgramData\chocolatey\bin"),
            Path.home() / "AppData" / "Local" / "Programs" / "ffmpeg",
            winget_glob,
        ):
            if not root.exists():
                continue
            for cand in root.rglob(f"{name}.exe"):
                return str(cand)
    return None


def _subprocess_flags() -> int:
    if os.name == "nt":
        return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return 0


def probe_video_metadata(path: Path) -> tuple[str, str, float]:
    """Return (MM:SS duration, WxH resolution, duration_seconds) using ffprobe when available."""
    ffprobe = _find_binary("ffprobe")
    if not ffprobe or not path.is_file():
        return "", "", 0.0
    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height:format=duration",
                "-of",
                "default=noprint_wrappers=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=4,
            creationflags=_subprocess_flags(),
        )
        if proc.returncode != 0:
            return "", "", 0.0
        vals: dict[str, str] = {}
        for line in proc.stdout.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip()
        dur_sec = float(vals.get("duration") or 0.0)
        mins, secs = divmod(max(0, int(dur_sec)), 60)
        hrs, mins = divmod(mins, 60)
        dur_str = f"{hrs:02d}:{mins:02d}:{secs:02d}" if hrs > 0 else (f"{mins:02d}:{secs:02d}" if dur_sec > 0 else "")
        w = vals.get("width", "")
        h = vals.get("height", "")
        res_str = f"{w}x{h}" if w.isdigit() and h.isdigit() else ""
        return dur_str, res_str, dur_sec
    except Exception:
        return "", "", 0.0


def extract_video_frame_pil(path: Path, at_seconds: float = 1.0, *, max_width: int = 720) -> Image.Image | None:
    """Extract a crisp RGB frame from a local video via ffmpeg."""
    ffmpeg = _find_binary("ffmpeg")
    if not ffmpeg or not path.is_file():
        return None
    for seek in (max(0.0, at_seconds), 0.0):
        try:
            proc = subprocess.run(
                [
                    ffmpeg,
                    "-v",
                    "error",
                    "-ss",
                    f"{seek:.2f}",
                    "-i",
                    str(path),
                    "-frames:v",
                    "1",
                    "-vf",
                    f"scale='min({max_width},iw)':-2",
                    "-f",
                    "image2pipe",
                    "-vcodec",
                    "png",
                    "-",
                ],
                capture_output=True,
                timeout=6,
                creationflags=_subprocess_flags(),
            )
            if proc.returncode == 0 and proc.stdout:
                with Image.open(io.BytesIO(proc.stdout)) as im:
                    return im.convert("RGB")
        except Exception:
            continue
    return None


def extract_pdf_cover_pil(path: Path, *, scale: float = 0.75) -> Image.Image | None:
    """Render first page of a local PDF cleanly via pypdfium2."""
    if not path.is_file():
        return None
    try:
        import pypdfium2 as pdfium  # type: ignore

        doc = pdfium.PdfDocument(str(path))
        if len(doc) == 0:
            doc.close()
            return None
        page = doc[0]
        bitmap = page.render(scale=scale)
        pil = bitmap.to_pil().convert("RGB")
        page.close()
        doc.close()
        return pil
    except Exception:
        return None


def _fetch_remote_image_pil(url: str, *, timeout: float = 6.0) -> Image.Image | None:
    if not url or not url.lower().startswith(("http://", "https://")):
        return None
    try:
        validate_public_http_url(url)
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": _PREVIEW_UA,
                "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
                "Referer": "https://www.instagram.com/" if "cdninstagram" in url.lower() else "",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(5_000_000)
        with Image.open(io.BytesIO(raw)) as im:
            return ImageOps.exif_transpose(im).convert("RGB")
    except Exception:
        return None


def _overlay_play_badge(img: Image.Image) -> Image.Image:
    """Draw a subtle translucent dark circle + crisp white play triangle in center."""
    out = img.convert("RGBA")
    overlay = Image.new("RGBA", out.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    cx, cy = out.size[0] // 2, out.size[1] // 2
    rad = max(12, min(out.size) // 5)
    draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=(15, 23, 42, 175), outline=(255, 255, 255, 200), width=2)
    tri_r = max(5, rad // 2)
    tri = [
        (cx - tri_r // 2 + 1, cy - tri_r + 1),
        (cx - tri_r // 2 + 1, cy + tri_r - 1),
        (cx + tri_r, cy),
    ]
    draw.polygon(tri, fill=(255, 255, 255, 240))
    return Image.alpha_composite(out, overlay).convert("RGB")


def _load_source_image(
    *,
    file_path: Path | None,
    ext: str,
    thumbnail_url: str,
    max_width: int = 720,
) -> Image.Image | None:
    if thumbnail_url:
        remote = _fetch_remote_image_pil(thumbnail_url)
        if remote is not None:
            return remote
    if file_path and file_path.is_file():
        low_ext = (ext or file_path.suffix).lower()
        if is_image_ext(low_ext):
            try:
                with Image.open(file_path) as im:
                    rgb = ImageOps.exif_transpose(im).convert("RGB")
                    rgb.thumbnail((max_width, max_width), Image.Resampling.LANCZOS)
                    return rgb
            except Exception:
                return None
        if is_video_ext(low_ext):
            return extract_video_frame_pil(file_path, at_seconds=1.0, max_width=max_width)
        if low_ext == ".pdf":
            return extract_pdf_cover_pil(file_path, scale=0.6)
    return None


def load_thumbnail_pil(
    item: "SearchResult",
    *,
    thumbnail_url: str = "",
    size: tuple[int, int] = (92, 108),
) -> Image.Image | None:
    """Load, crop, badge, and cache a compact RGB thumbnail PIL Image for an item."""
    is_vid = is_video_source(item.ext, item.url, item.category, item.preview_text)
    file_path = None if item.is_link else item.path
    source_key = (
        thumbnail_url.strip()
        or (f"{file_path}:{item.mtime_ns}" if file_path and file_path.is_file() else "")
    )
    if not source_key:
        return None

    cache_key = (source_key, size[0], size[1], is_vid)
    with _CACHE_LOCK:
        cached = _THUMB_CACHE.get(cache_key)
        if cached is not None:
            _THUMB_CACHE.move_to_end(cache_key)
            return cached

    raw = _load_source_image(
        file_path=file_path,
        ext=item.ext,
        thumbnail_url=thumbnail_url.strip(),
        max_width=480,
    )
    if raw is None:
        return None

    fitted = ImageOps.fit(raw, size, method=Image.Resampling.LANCZOS)
    if is_vid:
        fitted = _overlay_play_badge(fitted)

    with _CACHE_LOCK:
        _THUMB_CACHE[cache_key] = fitted
        _THUMB_CACHE.move_to_end(cache_key)
        while len(_THUMB_CACHE) > _MAX_CACHE_ITEMS:
            _THUMB_CACHE.popitem(last=False)
    return fitted


def load_full_preview_payload(
    item: "SearchResult",
    *,
    thumbnail_url: str = "",
    max_size: tuple[int, int] = (700, 440),
) -> PreviewPayload:
    """Load high-res preview image (plus video storyboard frames for local videos)."""
    if not item.is_link and item.path.is_file():
        low_ext = (item.ext or item.path.suffix).lower()
        if is_image_ext(low_ext):
            try:
                with Image.open(item.path) as im:
                    orig_w, orig_h = im.size
                    rgb = ImageOps.exif_transpose(im).convert("RGB")
                    rgb.thumbnail(max_size, Image.Resampling.LANCZOS)
                    return PreviewPayload(
                        kind="image",
                        main_image=rgb,
                        storyboard=[],
                        subtitle=f"{low_ext.lstrip('.').upper()} Image · {orig_w}×{orig_h}",
                    )
            except Exception:
                pass
        if is_video_ext(low_ext):
            dur_str, res_str, dur_sec = probe_video_metadata(item.path)
            storyboard: list[tuple[str, Image.Image]] = []
            if dur_sec > 2.0:
                marks = [0.05, 0.28, 0.52, 0.78]
                for frac in marks:
                    ts = max(0.0, dur_sec * frac)
                    fr = extract_video_frame_pil(item.path, at_seconds=ts, max_width=240)
                    if fr is not None:
                        m, s = divmod(int(ts), 60)
                        storyboard.append((f"{m:02d}:{s:02d}", ImageOps.fit(fr, (148, 86), Image.Resampling.LANCZOS)))
            main_fr = extract_video_frame_pil(item.path, at_seconds=min(1.5, max(0.0, dur_sec * 0.15)), max_width=760)
            if main_fr is not None:
                main_fr.thumbnail(max_size, Image.Resampling.LANCZOS)
                main_fr = _overlay_play_badge(main_fr)
            info_bits = [b for b in (f"{low_ext.lstrip('.').upper()} Video", res_str, dur_str) if b]
            return PreviewPayload(
                kind="video",
                main_image=main_fr,
                storyboard=storyboard,
                subtitle=" · ".join(info_bits),
            )
        if low_ext == ".pdf":
            pdf_im = extract_pdf_cover_pil(item.path, scale=1.5)
            if pdf_im is not None:
                pdf_im.thumbnail(max_size, Image.Resampling.LANCZOS)
            pages = f"{item.page_count} pages" if item.page_count else "PDF Cover"
            return PreviewPayload(kind="pdf", main_image=pdf_im, storyboard=[], subtitle=pages)

    if item.is_link and thumbnail_url:
        remote = _fetch_remote_image_pil(thumbnail_url, timeout=8.0)
        if remote is not None:
            orig_w, orig_h = remote.size
            remote.thumbnail(max_size, Image.Resampling.LANCZOS)
            if is_video_source(item.ext, item.url, item.category, item.preview_text):
                remote = _overlay_play_badge(remote)
            return PreviewPayload(
                kind="link",
                main_image=remote,
                storyboard=[],
                subtitle=f"{item.category} Preview · {orig_w}×{orig_h}",
            )

    return PreviewPayload(kind="none", main_image=None, storyboard=[], subtitle="")
