"""Local HTTP Share Server, Mobile Direct-Share Web App & Browser Bookmarklet."""

from __future__ import annotations

import base64
import hmac
import html
import http.cookies
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
from dataclasses import dataclass
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

import qrcode
from PIL import Image

from doc_finder.auth import authenticate_local_account, get_active_account
from doc_finder.database import DocumentDatabase
from doc_finder.extractor import extract_document, is_supported_file
from doc_finder.icon_gen import ICON_PNG_PATH
from doc_finder.link_extractor import (
    detect_platform,
    extract_link_info,
    parse_shared_input,
    summarize_link_payload,
)
from doc_finder.paths import get_default_mobile_notes_dir
from doc_finder.summarizer import summarize_document

DEFAULT_SHARE_PORT = 8765
MAX_BRIDGE_CATALOG_BYTES = 16 * 1024 * 1024
MAX_BRIDGE_UPLOAD_BYTES = 200 * 1024 * 1024

_INVALID_SLUG_RE = re.compile(r"[^A-Za-z0-9_-]+")
_FALLBACK_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def get_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def get_lan_hostname() -> str:
    """Return mDNS-friendly hostname for local Wi-Fi URLs (no VPN needed)."""
    host = socket.gethostname().strip()
    if not host:
        return get_lan_ip()
    return host if host.lower().endswith(".local") else f"{host}.local"


FIREWALL_RULE_NAME = "RecallDesk Mobile Share"


def is_windows_firewall_port_allowed(port: int = DEFAULT_SHARE_PORT) -> bool:
    """Check whether Windows Defender Firewall has an enabled allow rule for RecallDesk Share."""
    if os.name != "nt":
        return True
    rc, out, _ = _run_quiet_cmd(
        ["netsh", "advfirewall", "firewall", "show", "rule", f"name={FIREWALL_RULE_NAME}"],
        timeout=3.0,
    )
    if rc == 0 and out:
        low = out.lower()
        if "enabled:" in low and "yes" in low and str(port) in low:
            return True
    return False


def ensure_windows_firewall_rule(port: int = DEFAULT_SHARE_PORT) -> tuple[bool, str]:
    """Ensure Windows Defender Firewall allows inbound TCP connections to RecallDesk on Wi-Fi."""
    if os.name != "nt":
        return True, "Firewall check skipped on non-Windows OS."
    add_args = (
        f'advfirewall firewall add rule name="{FIREWALL_RULE_NAME}" '
        f"dir=in action=allow protocol=TCP localport={int(port)} profile=private,domain,public"
    )
    _run_quiet_cmd(["netsh", "advfirewall", "firewall", "delete", "rule", f"name={FIREWALL_RULE_NAME}"], timeout=4.0)
    rc, _out, err = _run_quiet_cmd(["netsh", *add_args.split()], timeout=4.0)
    if rc == 0 and is_windows_firewall_port_allowed(port):
        return True, f"Windows Firewall opened for Wi-Fi port {port}."

    # Standard user session needs UAC elevation for netsh firewall modification
    ps_cmd = (
        f"Start-Process -FilePath 'netsh' "
        f"-ArgumentList 'advfirewall firewall delete rule name=\"{FIREWALL_RULE_NAME}\"' -WindowStyle Hidden -Wait; "
        f"Start-Process -FilePath 'netsh' "
        f"-ArgumentList 'advfirewall firewall add rule name=\"{FIREWALL_RULE_NAME}\" dir=in action=allow protocol=TCP localport={int(port)} profile=private,domain,public' "
        f"-Verb RunAs -WindowStyle Hidden -Wait"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            timeout=45.0,
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"Could not elevate Firewall rule: {exc}"

    if is_windows_firewall_port_allowed(port):
        return True, f"Windows Firewall opened for Wi-Fi port {port}."
    return False, err or "Windows Firewall prompt was cancelled or blocked."


@dataclass(frozen=True)
class TailscaleStatus:
    """Detected Tailscale client and Tailscale Serve HTTPS proxy state."""

    installed: bool
    running: bool
    dns_name: str
    https_url: str
    serve_active: bool
    detail: str
    exe_path: str = ""


def _find_tailscale_exe() -> str:
    found = shutil.which("tailscale")
    if found:
        return found
    if os.name == "nt":
        for candidate in (
            r"C:\Program Files\Tailscale\tailscale.exe",
            r"C:\Program Files (x86)\Tailscale\tailscale.exe",
        ):
            if os.path.exists(candidate):
                return candidate
    return ""


def _run_quiet_cmd(cmd: list[str], *, timeout: float = 3.0) -> tuple[int, str, str]:
    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "timeout": timeout,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        proc = subprocess.run(cmd, **kwargs)
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)


def get_tailscale_status(port: int = DEFAULT_SHARE_PORT, token: str = "") -> TailscaleStatus:
    """Inspect local Tailscale installation, node DNS name, and HTTPS Serve status."""
    exe = _find_tailscale_exe()
    if not exe:
        return TailscaleStatus(
            installed=False,
            running=False,
            dns_name="",
            https_url="",
            serve_active=False,
            detail="Tailscale not installed",
            exe_path="",
        )

    rc, out, err = _run_quiet_cmd([exe, "status", "--json"], timeout=2.5)
    if rc != 0 or not out:
        return TailscaleStatus(
            installed=True,
            running=False,
            dns_name="",
            https_url="",
            serve_active=False,
            detail=err or "Tailscale is stopped or not signed in",
            exe_path=exe,
        )
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        data = {}

    backend_state = str(data.get("BackendState") or "")
    self_info = data.get("Self") or {}
    dns_name = str(self_info.get("DNSName") or "").strip().rstrip(".")
    running = backend_state == "Running" and bool(dns_name)
    if not running:
        return TailscaleStatus(
            installed=True,
            running=False,
            dns_name=dns_name,
            https_url="",
            serve_active=False,
            detail=f"Tailscale state: {backend_state or 'Not signed in'}",
            exe_path=exe,
        )

    serve_active = False
    src_rc, src_out, _ = _run_quiet_cmd([exe, "serve", "status", "--json"], timeout=2.5)
    if src_rc == 0 and src_out and src_out != "{}":
        try:
            serve_data = json.loads(src_out)
            if isinstance(serve_data, dict) and (serve_data.get("Web") or serve_data.get("TCP")):
                serve_active = str(port) in src_out or bool(serve_data.get("Web"))
        except json.JSONDecodeError:
            serve_active = str(port) in src_out

    tok_suffix = f"/?{urllib.parse.urlencode({'token': token})}" if token else "/"
    https_url = f"https://{dns_name}{tok_suffix}"
    detail = (
        f"Tailscale HTTPS active (https://{dns_name})"
        if serve_active
        else f"Tailscale connected ({dns_name}) — click Enable HTTPS"
    )
    return TailscaleStatus(
        installed=True,
        running=True,
        dns_name=dns_name,
        https_url=https_url,
        serve_active=serve_active,
        detail=detail,
        exe_path=exe,
    )


def enable_tailscale_serve(port: int = DEFAULT_SHARE_PORT) -> tuple[bool, str]:
    """Expose local RecallDesk HTTP port over private Tailscale HTTPS (`tailscale serve --bg`)."""
    exe = _find_tailscale_exe()
    if not exe:
        return False, "Tailscale executable was not found on this PC."
    rc, out, err = _run_quiet_cmd([exe, "serve", "--bg", f"http://127.0.0.1:{port}"], timeout=8.0)
    if rc != 0:
        rc2, out2, err2 = _run_quiet_cmd([exe, "serve", "--bg", str(port)], timeout=8.0)
        if rc2 != 0:
            return False, (err2 or err or out2 or out or "Could not start tailscale serve.")
    return True, "Tailscale HTTPS Serve enabled!"


def make_qr_pil_image(data: str, *, box_size: int = 6, border: int = 2) -> Image.Image:
    """Generate a crisp PIL QR code image for scanning the Mobile Share URL."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=box_size,
        border=border,
    )
    qr.add_data(data)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#0B1120", back_color="#FFFFFF")
    return img.convert("RGB")


def get_bookmarklet_code(port: int = DEFAULT_SHARE_PORT, token: str = "") -> str:
    """Single-click browser bookmarklet that sends current page URL, title, and selection."""
    tok_js = json.dumps(token)
    js = (
        "javascript:(()=>{const u=location.href,t=document.title,"
        "s=(window.getSelection?window.getSelection().toString():'')||"
        "(document.querySelector('meta[name=description]')?.content||'');"
        f"const k={tok_js};"
        "fetch('http://127.0.0.1:"
        f"{port}"
        "/save',{method:'POST',headers:{'Content-Type':'application/json','X-RecallDesk-Token':k},"
        "body:JSON.stringify({url:u,title:t,selected_text:s,token:k})})"
        ".then(r=>r.json()).then(d=>alert(d.message||'Saved to RecallDesk!'))"
        ".catch(()=>window.open('http://127.0.0.1:"
        f"{port}"
        "/?token='+encodeURIComponent(k)+'&url='+encodeURIComponent(u),'_blank'));})();"
    )
    return js


def save_link_from_payload(
    db: DocumentDatabase,
    *,
    raw_url_or_text: str,
    note: str = "",
    browser_title: str = "",
    selected_text: str = "",
) -> tuple[int, str, str]:
    """Process a shared URL or browser bookmarklet payload and store it in RecallDesk."""
    url, inline_note = parse_shared_input(raw_url_or_text)
    if not url:
        raise ValueError("No valid http(s) URL found.")

    combined_note = " ".join(p for p in (inline_note, note.strip()) if p).strip()

    if browser_title or selected_text:
        platform = detect_platform(url)
        fetched = extract_link_info(url, user_note=combined_note)
        merged_body = "\n\n".join(
            p for p in (selected_text.strip(), fetched.content) if p
        )
        enriched = summarize_link_payload(
            url=fetched.url,
            platform=platform,
            title=browser_title.strip() or fetched.title,
            author=fetched.author,
            body_text=merged_body,
            shared_note=combined_note,
            fetch_note="Saved from browser tab + RecallDesk",
        )
    else:
        enriched = extract_link_info(url, user_note=combined_note)

    link_id = db.upsert_link(
        url=enriched.url,
        platform=enriched.platform,
        title=enriched.title,
        author=enriched.author,
        description=enriched.description,
        keywords=enriched.keywords,
        content=enriched.content,
        user_notes=combined_note,
    )
    return link_id, enriched.title, enriched.fetch_note


def save_mobile_note_from_payload(
    db: DocumentDatabase,
    *,
    text: str,
    title: str = "",
    note: str = "",
    notes_dir: Path | None = None,
) -> tuple[Path, str, str]:
    """Save a plain-text mobile share (quote, memo, highlight) as an indexed .md note."""
    clean_text = text.strip()
    if not clean_text:
        raise ValueError("Shared note text is empty.")

    target_dir = (notes_dir or get_default_mobile_notes_dir()).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    if str(target_dir) not in db.get_watch_folders():
        db.add_watch_folder(str(target_dir))

    first_line = next((ln.strip() for ln in clean_text.splitlines() if ln.strip()), "Mobile Note")
    clean_title = title.strip() or (first_line[:64] + ("…" if len(first_line) > 64 else ""))
    slug = _INVALID_SLUG_RE.sub("-", clean_title).strip("-")[:48] or "mobile-note"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = target_dir / f"{stamp}_{slug}.md"
    counter = 2
    while dest.exists():
        dest = target_dir / f"{stamp}_{slug}_{counter}.md"
        counter += 1

    clean_note = note.strip()
    md_lines = [
        "---",
        f"title: {json.dumps(clean_title, ensure_ascii=False)}",
        "source: \"Mobile Direct Share\"",
        f"date: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "---",
        "",
        f"# {clean_title}",
        "",
        clean_text,
    ]
    if clean_note:
        md_lines.extend(["", "## Note", "", clean_note])
    md_lines.append("")
    raw_md = "\n".join(md_lines)
    dest.write_text(raw_md, encoding="utf-8")

    st = dest.stat()
    desc = " ".join(clean_text.split())[:220]
    db.upsert_document(
        path=dest,
        size_bytes=st.st_size,
        mtime_ns=st.st_mtime_ns,
        page_count=None,
        category="Mobile Note",
        description=desc,
        keywords="mobile, quick note",
        preview_text=clean_text[:4000],
        content=f"{clean_title}\n{clean_text}\n{clean_note}".strip(),
    )
    if clean_note:
        with db._connect() as conn:
            row = conn.execute("SELECT id FROM documents WHERE path = ?", (str(dest),)).fetchone()
        if row:
            db.update_item_details(
                int(row["id"]),
                is_link=False,
                title=dest.name,
                author="",
                description=desc,
                keywords="mobile, quick note",
                user_notes=clean_note,
                content=clean_text,
            )

    return dest, clean_title, "Saved as mobile Markdown note"


def get_bridge_inbox_dir() -> Path:
    """Return organized PC destination for files uploaded from RecallMobile."""
    preferred = Path(r"E:\Personal_Documents\From_Phone")
    if os.name == "nt" and Path("E:\\").exists():
        return preferred
    return Path.home() / "Documents" / "RecallDesk From Phone"


def save_uploaded_file_from_bridge(
    db: DocumentDatabase,
    *,
    filename: str,
    raw_bytes: bytes,
    category_hint: str = "",
) -> tuple[Path, str]:
    """Store an uploaded phone file safely on PC and index its contents in RecallDesk."""
    clean_name = Path(filename or "phone_file.bin").name
    clean_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", clean_name).strip() or "phone_file.bin"
    dest_dir = get_bridge_inbox_dir().resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)
    if str(dest_dir) not in db.get_watch_folders():
        db.add_watch_folder(str(dest_dir))

    dest = dest_dir / clean_name
    stem, suffix = dest.stem, dest.suffix
    counter = 1
    while dest.exists():
        dest = dest_dir / f"{stem} ({counter}){suffix}"
        counter += 1

    dest.write_bytes(raw_bytes)
    st = dest.stat()
    if is_supported_file(dest):
        ex = extract_document(dest)
        sm = summarize_document(dest, ex)
        desc = sm.description
        kw = sm.keywords
        prev = sm.preview_text
        content = ex.text
        page_count = ex.page_count
        cat = category_hint.strip() or sm.category
    else:
        desc = f"Uploaded from RecallMobile ({dest.suffix.upper().lstrip('.') or 'FILE'}, {st.st_size:,} bytes)."
        kw = f"phone, upload, {dest.stem}"
        prev = ""
        content = ""
        page_count = None
        cat = category_hint.strip() or "From Phone"

    db.upsert_document(
        path=dest,
        size_bytes=st.st_size,
        mtime_ns=st.st_mtime_ns,
        page_count=page_count,
        category=cat,
        description=desc,
        keywords=kw,
        preview_text=prev,
        content=content,
    )
    return dest, desc


def save_shared_payload(
    db: DocumentDatabase,
    *,
    raw_url_or_text: str,
    note: str = "",
    browser_title: str = "",
    selected_text: str = "",
    notes_dir: Path | None = None,
) -> tuple[str, str, str]:
    """Save either a shared URL (Reel/Short/Post/Article) or a plain-text mobile note."""
    combined_input = "\n".join(p for p in (raw_url_or_text.strip(), selected_text.strip()) if p).strip()
    url, _inline = parse_shared_input(combined_input)
    if url:
        _lid, title, fetch_note = save_link_from_payload(
            db,
            raw_url_or_text=raw_url_or_text.strip() or combined_input,
            note=note,
            browser_title=browser_title,
            selected_text=selected_text,
        )
        return "link", title, fetch_note

    if not combined_input:
        raise ValueError("Please paste a link or note text to save.")

    _path, title, fetch_note = save_mobile_note_from_payload(
        db,
        text=combined_input,
        title=browser_title,
        note=note,
        notes_dir=notes_dir,
    )
    return "note", title, fetch_note


_SHARE_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
  <meta name="theme-color" content="#0B1120" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
  <link rel="manifest" href="/manifest.webmanifest?token={{TOKEN_Q}}" />
  <link rel="icon" href="/icon.png" />
  <title>RecallDesk Mobile Share</title>
  <style>
    :root { --bg:#0B1120; --panel:#111827; --surface:#1E293B; --border:#1F283B; --text:#EEF2FA; --muted:#94A3B8; --primary:#2563EB; --primary-h:#1D4ED8; }
    * { box-sizing:border-box; }
    body { font-family: system-ui, -apple-system, Segoe UI, sans-serif; background:var(--bg); color:var(--text); margin:0; padding:16px; }
    .wrap { max-width:560px; margin:8px auto 32px; }
    .card { background:var(--panel); border:1px solid var(--border); border-radius:14px; padding:18px; box-shadow:0 12px 30px rgba(0,0,0,.35); margin-bottom:14px; }
    .hdr { display:flex; align-items:center; justify-content:space-between; gap:10px; margin-bottom:6px; }
    h1 { font-size:19px; margin:0; }
    .badge { font-size:11px; font-weight:700; padding:4px 8px; border-radius:999px; background:#1E3A5F; color:#60A5FA; }
    .badge.ok { background:#064E3B; color:#6EE7B7; }
    .badge.off { background:#451A03; color:#FCD34D; }
    .queue-bar { margin-top:12px; padding:11px 13px; border-radius:10px; background:#1E293B; border:1px solid #334155; display:none; }
    .queue-bar p { margin:0 0 8px; font-size:12.5px; color:#E2E8F0; line-height:1.4; }
    .queue-actions { display:flex; flex-wrap:wrap; gap:8px; }
    .btn-sec { padding:8px 12px; border-radius:8px; border:1px solid #475569; background:#0F172A; color:#93C5FD; font-size:12.5px; font-weight:600; cursor:pointer; }
    p.sub { color:var(--muted); font-size:13.5px; line-height:1.45; margin:0 0 14px; }
    label { display:flex; align-items:center; justify-content:space-between; font-size:12.5px; font-weight:600; margin:12px 0 6px; color:#CBD5E1; }
    .paste-btn { background:var(--surface); border:1px solid #334155; color:#93C5FD; font-size:12px; font-weight:600; padding:5px 10px; border-radius:8px; cursor:pointer; }
    input, textarea { width:100%; padding:12px; border-radius:10px; border:1px solid #334155; background:var(--bg); color:var(--text); font-size:15px; font-family:inherit; }
    input:focus, textarea:focus { outline:2px solid var(--primary); border-color:transparent; }
    .chips { display:flex; flex-wrap:wrap; gap:6px; margin-top:8px; }
    .chip { background:var(--surface); border:1px solid #334155; color:#CBD5E1; font-size:12px; padding:6px 10px; border-radius:8px; cursor:pointer; }
    .chip:active { background:#1E3A5F; color:#93C5FD; }
    .btn-primary { margin-top:16px; width:100%; padding:13px; border:0; border-radius:10px; background:var(--primary); color:#fff; font-size:15px; font-weight:700; cursor:pointer; }
    .btn-primary:hover { background:var(--primary-h); }
    .btn-primary:disabled { opacity:0.65; cursor:wait; }
    .msg { margin-top:14px; padding:11px 13px; border-radius:10px; background:#064E3B; color:#A7F3D0; font-size:13.5px; line-height:1.4; }
    .err { background:#450A0A; color:#FCA5A5; }
    .row-link { display:inline-block; margin-top:12px; color:#60A5FA; font-size:13px; font-weight:600; text-decoration:none; }
    .recent-title { font-size:12px; text-transform:uppercase; letter-spacing:0.06em; color:var(--muted); font-weight:700; margin:0 0 10px; }
    .item { padding:10px 0; border-top:1px solid var(--border); }
    .item:first-of-type { border-top:0; padding-top:2px; }
    .item-name { font-size:14px; font-weight:600; color:var(--text); }
    .item-meta { font-size:12px; color:var(--muted); margin-top:2px; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="card">
      <div class="hdr">
        <h1>Send to RecallDesk</h1>
        <span class="badge" id="syncBadge">Direct Mobile</span>
      </div>
      <p class="sub">Share any Instagram Reel, YouTube Short, LinkedIn post, link, or quick note directly to your PC — no WhatsApp needed.</p>
      <form id="shareForm" method="POST" action="/save">
        <input type="hidden" name="token" value="{{TOKEN}}" />
        <input type="hidden" name="title" id="titleField" value="{{PREFILL_TITLE}}" />
        <label for="url">
          <span>Link or Note Text</span>
          <button type="button" class="paste-btn" id="pasteBtn">Paste from Clipboard</button>
        </label>
        <textarea id="url" name="url" rows="3" required placeholder="Paste a URL or type a quick note...">{{PREFILL_URL}}</textarea>
        <label for="note">Your Note / Topics (optional)</label>
        <input id="note" name="note" type="text" value="{{PREFILL_NOTE}}" placeholder="e.g. GST 17(5), DCF terminal value, study..." />
        <div class="chips" aria-label="Quick topic tags">
          <button type="button" class="chip" data-tag="GST">+ GST</button>
          <button type="button" class="chip" data-tag="Finance">+ Finance</button>
          <button type="button" class="chip" data-tag="Audit">+ Audit</button>
          <button type="button" class="chip" data-tag="Study">+ Study</button>
          <button type="button" class="chip" data-tag="Watch Later">+ Watch Later</button>
        </div>
        <button type="submit" class="btn-primary" id="saveBtn">Save to RecallDesk</button>
      </form>
      <div id="statusArea">{{STATUS_BLOCK}}</div>
      <div class="queue-bar" id="queueBar">
        <p id="queueText"></p>
        <div class="queue-actions">
          <button type="button" class="btn-sec" id="flushBtn">Sync Queued Items Now</button>
          <button type="button" class="btn-sec" id="driveBtn">Save to Google Drive Inbox</button>
        </div>
      </div>
      <a class="row-link" href="/mobile-setup?token={{TOKEN_Q}}">No-VPN Setup &amp; Google Drive Guide →</a>
    </div>

    <div class="card">
      <div class="recent-title">Recent Saves on PC</div>
      <div id="recentList"><div class="item-meta">Loading recent items…</div></div>
    </div>
  </div>
  <script>
    const TOKEN = {{TOKEN_JS}};
    const form = document.getElementById('shareForm');
    const urlBox = document.getElementById('url');
    const noteBox = document.getElementById('note');
    const titleField = document.getElementById('titleField');
    const saveBtn = document.getElementById('saveBtn');
    const statusArea = document.getElementById('statusArea');
    const recentList = document.getElementById('recentList');
    const syncBadge = document.getElementById('syncBadge');
    const queueBar = document.getElementById('queueBar');
    const queueText = document.getElementById('queueText');
    const QUEUE_KEY = 'recalldesk_offline_queue_v1';

    function readQueue() {
      try { return JSON.parse(localStorage.getItem(QUEUE_KEY) || '[]'); } catch (_) { return []; }
    }
    function writeQueue(items) {
      try { localStorage.setItem(QUEUE_KEY, JSON.stringify(items)); } catch (_) {}
      renderQueue();
    }
    function renderQueue() {
      const q = readQueue();
      if (q.length > 0) {
        queueBar.style.display = 'block';
        queueText.textContent = q.length + ' item(s) waiting in offline phone queue. Auto-syncs when PC is online, or tap Save to Google Drive Inbox.';
      } else {
        queueBar.style.display = 'none';
      }
    }

    async function postToPC(payload) {
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), 5500);
      try {
        const resp = await fetch('/save', {
          method: 'POST',
          headers: {'Content-Type': 'application/json', 'X-RecallDesk-Token': TOKEN},
          body: JSON.stringify({...payload, token: TOKEN}),
          signal: ctrl.signal
        });
        const data = await resp.json();
        return {ok: resp.ok && data.ok, data};
      } finally {
        clearTimeout(timer);
      }
    }

    async function flushOfflineQueue() {
      const q = readQueue();
      if (!q.length) return 0;
      let synced = 0;
      const remain = [];
      for (let i = 0; i < q.length; i++) {
        try {
          const res = await postToPC(q[i]);
          if (res.ok) synced++;
          else remain.push(q[i]);
        } catch (_) {
          for (let j = i; j < q.length; j++) remain.push(q[j]);
          break;
        }
      }
      writeQueue(remain);
      if (synced > 0) {
        statusArea.innerHTML = '<div class="msg"></div>';
        statusArea.firstChild.textContent = '✓ Auto-synced ' + synced + ' queued item(s) to RecallDesk!';
        loadRecent();
      }
      return synced;
    }

    async function exportToDriveInbox(itemsOverride) {
      const items = itemsOverride && itemsOverride.length ? itemsOverride : readQueue();
      const raw = urlBox.value.trim();
      const payload = items.length ? items : (raw ? [{url: raw, note: noteBox.value.trim(), title: titleField.value.trim(), created_at: new Date().toISOString()}] : []);
      if (!payload.length) {
        statusArea.innerHTML = '<div class="msg err">Paste a link or note first, or queue an item offline.</div>';
        return;
      }
      const fname = 'recalldesk_share_' + Date.now() + '.json';
      const jsonText = JSON.stringify(payload.length === 1 ? payload[0] : payload, null, 2);
      const blob = new Blob([jsonText], {type: 'application/json'});
      try {
        const file = new File([blob], fname, {type: 'application/json'});
        if (navigator.canShare && navigator.canShare({files: [file]})) {
          await navigator.share({files: [file], title: 'Save to RecallDesk Inbox'});
          statusArea.innerHTML = '<div class="msg">Choose Google Drive → RecallDesk Inbox to finish offline save!</div>';
          return;
        }
      } catch (err) {
        if (err && err.name === 'AbortError') return;
      }
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = fname;
      a.click();
      statusArea.innerHTML = '<div class="msg">Downloaded ' + fname + ' — upload it to Google Drive → RecallDesk Inbox.</div>';
    }

    document.getElementById('flushBtn').addEventListener('click', () => flushOfflineQueue());
    document.getElementById('driveBtn').addEventListener('click', () => exportToDriveInbox());

    async function checkOnlineAndSync() {
      try {
        const ctrl = new AbortController();
        const t = setTimeout(() => ctrl.abort(), 3000);
        const r = await fetch('/ping', {signal: ctrl.signal, cache: 'no-store'});
        clearTimeout(t);
        if (r.ok) {
          syncBadge.textContent = '● PC Online';
          syncBadge.className = 'badge ok';
          await flushOfflineQueue();
          loadRecent();
          return;
        }
      } catch (_) {}
      syncBadge.textContent = '● Offline / Drive';
      syncBadge.className = 'badge off';
    }

    function hydrateFromQueryParams() {
      try {
        const qp = new URLSearchParams(window.location.search);
        const qpUrl = qp.get('url') || '';
        const qpText = qp.get('text') || '';
        const combined = [qpUrl, qpText].filter(Boolean).join('\n').trim();
        if (!urlBox.value.trim() && combined) {
          urlBox.value = combined;
        }
        if (!titleField.value.trim() && qp.get('title')) {
          titleField.value = qp.get('title') || '';
        }
        if (!noteBox.value.trim() && qp.get('note')) {
          noteBox.value = qp.get('note') || '';
        }
      } catch (_) {}
    }

    document.getElementById('pasteBtn').addEventListener('click', async () => {
      try {
        const clip = await navigator.clipboard.readText();
        if (clip) { urlBox.value = clip; urlBox.focus(); }
      } catch (e) {
        urlBox.focus();
        statusArea.innerHTML = '<div class="msg err">Browser blocked clipboard read — tap inside the box and press Paste.</div>';
      }
    });

    document.querySelectorAll('.chip').forEach(btn => {
      btn.addEventListener('click', () => {
        const tag = btn.dataset.tag;
        const cur = noteBox.value.trim();
        if (!cur.toLowerCase().includes(tag.toLowerCase())) {
          noteBox.value = cur ? (cur + ', ' + tag) : tag;
        }
      });
    });

    async function loadRecent() {
      try {
        const r = await fetch('/recent?token=' + encodeURIComponent(TOKEN));
        const d = await r.json();
        if (!d.items || !d.items.length) {
          recentList.innerHTML = '<div class="item-meta">No items saved yet.</div>';
          return;
        }
        recentList.innerHTML = d.items.map(it =>
          '<div class="item"><div class="item-name"></div><div class="item-meta"></div></div>'
        ).join('');
        const nodes = recentList.querySelectorAll('.item');
        d.items.forEach((it, idx) => {
          nodes[idx].querySelector('.item-name').textContent = it.title;
          nodes[idx].querySelector('.item-meta').textContent = it.category + (it.note ? ' · ' + it.note : '');
        });
      } catch (_) {}
    }

    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const raw = urlBox.value.trim();
      if (!raw) return;
      const item = {url: raw, note: noteBox.value.trim(), title: titleField.value.trim(), created_at: new Date().toISOString()};
      saveBtn.disabled = true;
      saveBtn.textContent = 'Saving…';
      statusArea.innerHTML = '';
      try {
        const res = await postToPC(item);
        if (res.ok) {
          statusArea.innerHTML = '<div class="msg"></div>';
          statusArea.firstChild.textContent = '✓ ' + res.data.message;
          urlBox.value = '';
          noteBox.value = '';
          titleField.value = '';
          syncBadge.textContent = '● PC Online';
          syncBadge.className = 'badge ok';
          await flushOfflineQueue();
          loadRecent();
        } else {
          statusArea.innerHTML = '<div class="msg err"></div>';
          statusArea.firstChild.textContent = res.data.message || 'Could not save item.';
        }
      } catch (e) {
        const q = readQueue();
        q.push(item);
        writeQueue(q);
        urlBox.value = '';
        noteBox.value = '';
        titleField.value = '';
        syncBadge.textContent = '● Offline Queue';
        syncBadge.className = 'badge off';
        statusArea.innerHTML = '<div class="msg err">PC is offline or unreachable — saved to phone queue! It will auto-sync when PC wakes, or tap "Save to Google Drive Inbox" below.</div>';
      } finally {
        saveBtn.disabled = false;
        saveBtn.textContent = 'Save to RecallDesk';
      }
    });

    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js?token=' + encodeURIComponent(TOKEN)).catch(() => {});
    }
    hydrateFromQueryParams();
    window.addEventListener('online', () => checkOnlineAndSync());
    renderQueue();
    checkOnlineAndSync();
  </script>
</body>
</html>"""


_MOBILE_SETUP_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="theme-color" content="#0B1120" />
  <title>Phone Share Sheet Setup — RecallDesk</title>
  <style>
    body { font-family: system-ui, -apple-system, sans-serif; background:#0B1120; color:#EEF2FA; margin:0; padding:16px; }
    .wrap { max-width:580px; margin:8px auto 32px; }
    .card { background:#111827; border:1px solid #1F283B; border-radius:14px; padding:18px; margin-bottom:14px; }
    h1 { font-size:19px; margin:0 0 6px; }
    h2 { font-size:15.5px; margin:0 0 8px; color:#93C5FD; }
    p, li { color:#CBD5E1; font-size:13.5px; line-height:1.5; }
    ol { padding-left:20px; margin:8px 0; }
    code, pre { background:#0B1120; border:1px solid #334155; border-radius:8px; padding:8px 10px; font-size:12px; color:#E2E8F0; display:block; overflow-x:auto; white-space:pre-wrap; word-break:break-all; }
    .btn { display:inline-block; margin-top:8px; padding:9px 13px; border-radius:8px; border:0; background:#2563EB; color:#fff; font-size:13px; font-weight:600; cursor:pointer; }
    .back { color:#60A5FA; text-decoration:none; font-size:13.5px; font-weight:600; display:inline-block; margin-bottom:12px; }
  </style>
</head>
<body>
  <div class="wrap">
    <a class="back" href="/?token={{TOKEN_Q}}">← Back to RecallDesk Mobile</a>
    <div class="card">
      <h1>Mobile ↔ Desktop Without Using a VPN</h1>
      <p>Connect over <strong>Home Wi-Fi</strong> directly when at home, and use <strong>Google Drive Inbox + Cloud Backup</strong> anywhere on 4G/5G or when your PC is asleep — zero VPN toggling needed.</p>
    </div>

    <div class="card">
      <h2>1. Home Wi-Fi Direct (No VPN — Fastest at Home)</h2>
      <ol>
        <li>Keep phone and PC on the same Wi-Fi (Firewall port open in RecallDesk → Phone &amp; Drive).</li>
        <li>Open your local Wi-Fi QR link in Chrome on Android and tap <strong>⋮ → Add to home screen</strong> for one-tap capture.</li>
        <li>For native Android <strong>Share</strong> sheet on Wi-Fi without VPN, install free <strong>HTTP Shortcuts</strong> and point it to the endpoint below.</li>
      </ol>
    </div>

    <div class="card">
      <h2>2. Google Drive Inbox &amp; Backup (No VPN — Works Anywhere &amp; PC Off)</h2>
      <ol>
        <li>Save or share links/notes (<code>.txt</code>, <code>.url</code>, <code>.json</code>, or <code>.md</code>) into <strong>My Drive / RecallDesk Inbox</strong> from your phone, or tap <strong>Save to Google Drive Inbox</strong> above when offline.</li>
        <li>Your PC checks Google Drive automatically every 20 seconds and imports everything as soon as it is awake.</li>
        <li>RecallDesk also backs up your full database &amp; notes daily to <strong>My Drive / RecallDesk Backups</strong>.</li>
      </ol>
    </div>

    <div class="card">
      <h2>3. HTTP Shortcuts / Automation API (Wi-Fi LAN or Optional HTTPS)</h2>
      <ol>
        <li>Method: <code>POST</code> → URL: <code id="epUrl">{{SAVE_ENDPOINT}}</code>
          <button class="btn" onclick="copyEl('epUrl', this)">Copy Endpoint URL</button>
        </li>
        <li>Header <code>X-RecallDesk-Token</code> = <code id="tokVal">{{TOKEN}}</code>
          <button class="btn" onclick="copyEl('tokVal', this)">Copy Token</button>
        </li>
        <li>JSON Body: <code>{"text": "{share_text}", "note": ""}</code></li>
      </ol>
    </div>
  </div>
  <script>
    function copyEl(id, btn) {
      const txt = document.getElementById(id).textContent;
      navigator.clipboard.writeText(txt).then(() => {
        const old = btn.textContent;
        btn.textContent = 'Copied ✓';
        setTimeout(() => btn.textContent = old, 1400);
      });
    }
  </script>
</body>
</html>"""


class ShareServerManager:
    """Background HTTP server bound to localhost by default (opt-in LAN with token auth)."""

    def __init__(
        self,
        db: DocumentDatabase,
        *,
        port: int = DEFAULT_SHARE_PORT,
        lan_enabled: bool = False,
        auth_token: str | None = None,
        notes_dir: Path | None = None,
        on_saved: Callable[[str], None] | None = None,
        tunnel_manager=None,
        on_handover: Callable[[], None] | None = None,
    ) -> None:
        self.db = db
        self.port = port
        self.lan_enabled = lan_enabled
        self.auth_token = auth_token if auth_token is not None else db.get_or_create_share_token()
        self.notes_dir = notes_dir
        self.on_saved = on_saved
        self.tunnel_manager = tunnel_manager
        self.on_handover = on_handover
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._login_lock = threading.Lock()
        self._login_failures: dict[str, list[float]] = {}

    def start(self) -> bool:
        db = self.db
        on_saved = self.on_saved
        expected_token = self.auth_token
        notes_dir = self.notes_dir
        server_ref = self

        def is_authorized(provided: str) -> bool:
            if not expected_token:
                return True
            return hmac.compare_digest(
                (provided or "").encode("utf-8", errors="ignore"),
                expected_token.encode("utf-8"),
            )

        def _extract_request_token(handler_self, path: str, params: dict[str, list[str]]) -> str:
            q_tok = params.get("token", [""])[0]
            if q_tok:
                return q_tok
            h_tok = handler_self.headers.get("X-RecallDesk-Token", "")
            if h_tok:
                return h_tok
            if path.startswith("/share-target/"):
                path_tok = urllib.parse.unquote(path[len("/share-target/"):].split("/", 1)[0])
                if path_tok:
                    return path_tok
            raw_cookie = handler_self.headers.get("Cookie", "")
            if raw_cookie:
                jar = http.cookies.SimpleCookie()
                try:
                    jar.load(raw_cookie)
                except http.cookies.CookieError:
                    jar = None
                if jar and "recalldesk_token" in jar:
                    return urllib.parse.unquote(jar["recalldesk_token"].value)
            return ""

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def _send_cors(self) -> None:
                origin = self.headers.get("Origin") or ""
                if origin:
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-RecallDesk-Token")

            def _send_bytes(
                self,
                status: int,
                content_type: str,
                payload: bytes,
                *,
                cors: bool = False,
                auth_cookie: str = "",
            ) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                if cors:
                    self._send_cors()
                if auth_cookie:
                    safe_cookie = urllib.parse.quote(auth_cookie, safe="")
                    self.send_header(
                        "Set-Cookie",
                        f"recalldesk_token={safe_cookie}; Path=/; SameSite=Lax; Max-Age=31536000",
                    )
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def _send_json(self, status: int, obj: dict) -> None:
                self._send_bytes(
                    status,
                    "application/json; charset=utf-8",
                    json.dumps(obj).encode("utf-8"),
                    cors=True,
                )

            def do_OPTIONS(self):  # noqa: N802
                self.send_response(204)
                self._send_cors()
                self.end_headers()

            def do_GET(self):  # noqa: N802
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                params = urllib.parse.parse_qs(parsed.query)

                if path == "/ping":
                    self._send_json(200, {
                        "ok": True,
                        "app": "RecallDesk",
                        "port": server_ref.port,
                        "lan_enabled": server_ref.lan_enabled,
                    })
                    return

                if path == "/icon.png":
                    icon_bytes = (
                        ICON_PNG_PATH.read_bytes()
                        if ICON_PNG_PATH.exists()
                        else base64.b64decode(_FALLBACK_PNG_B64)
                    )
                    self._send_bytes(200, "image/png", icon_bytes)
                    return

                if path == "/sw.js":
                    sw_tok = urllib.parse.quote(params.get("token", [""])[0], safe="")
                    shell_url = f"/?token={sw_tok}" if sw_tok else "/"
                    manifest_url = f"/manifest.webmanifest?token={sw_tok}" if sw_tok else "/manifest.webmanifest"
                    share_action_url = f"/share-target/{sw_tok}" if sw_tok else "/share-target"
                    sw = (
                        "const CACHE='recalldesk-mobile-v3';\n"
                        f"const PRECACHE={json.dumps([shell_url, '/icon.png', manifest_url, share_action_url])};\n"
                        "self.addEventListener('install', e => {\n"
                        "  e.waitUntil(caches.open(CACHE).then(c => c.addAll(PRECACHE)).catch(()=>{}));\n"
                        "  self.skipWaiting();\n"
                        "});\n"
                        "self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));\n"
                        "self.addEventListener('fetch', e => {\n"
                        "  if (e.request.method !== 'GET') return;\n"
                        "  const reqUrl = new URL(e.request.url);\n"
                        "  e.respondWith(\n"
                        "    fetch(e.request).then(resp => {\n"
                        "      if (resp && resp.ok && !reqUrl.pathname.startsWith('/share-target')) {\n"
                        "        const copy = resp.clone();\n"
                        "        caches.open(CACHE).then(c => c.put(e.request, copy)).catch(()=>{});\n"
                        "      }\n"
                        "      return resp;\n"
                        "    }).catch(() => caches.match(e.request).then(m => m || caches.match("
                        + json.dumps(shell_url)
                        + ")))\n"
                        "  );\n"
                        "});\n"
                    ).encode("utf-8")
                    self._send_bytes(200, "application/javascript; charset=utf-8", sw)
                    return

                req_token = _extract_request_token(self, path, params)
                if not is_authorized(req_token):
                    msg = b"Unauthorized: open RecallDesk -> Phone Share to scan the QR code or copy your tokenized URL."
                    self._send_bytes(403, "text/plain; charset=utf-8", msg)
                    return

                tok_q = urllib.parse.quote(expected_token, safe="")
                if path == "/manifest.webmanifest":
                    manifest = {
                        "name": "RecallDesk Mobile Share",
                        "short_name": "RecallDesk",
                        "scope": "/",
                        "start_url": f"/?token={tok_q}",
                        "display": "standalone",
                        "background_color": "#0B1120",
                        "theme_color": "#0B1120",
                        "icons": [{"src": "/icon.png", "sizes": "256x256", "type": "image/png"}],
                        "share_target": {
                            "action": f"/share-target/{tok_q}",
                            "method": "GET",
                            "params": {"title": "title", "text": "text", "url": "url"},
                        },
                    }
                    self._send_bytes(
                        200,
                        "application/manifest+json; charset=utf-8",
                        json.dumps(manifest).encode("utf-8"),
                    )
                    return

                if path == "/recent":
                    recent = db.search("", limit=8)
                    items_out = [
                        {
                            "title": r.filename or (r.url if r.is_link else r.path.name),
                            "category": r.category,
                            "kind": "link" if r.is_link else "document",
                            "note": r.user_notes[:80],
                        }
                        for r in recent
                    ]
                    self._send_json(200, {"ok": True, "items": items_out})
                    return

                if path == "/api/bridge/status":
                    doc_cnt, link_cnt, _cats = db.get_stats()
                    phone_cnt = db.get_mobile_item_count()
                    remote_url = (
                        str(getattr(server_ref.tunnel_manager, "public_url", "") or "")
                        if server_ref.tunnel_manager is not None
                        else ""
                    )
                    acct = get_active_account(db)
                    self._send_json(200, {
                        "ok": True,
                        "pc_name": socket.gethostname(),
                        "lan_ip": get_lan_ip(),
                        "port": server_ref.port,
                        "remote_url": remote_url,
                        "docs_count": doc_cnt,
                        "links_count": link_cnt,
                        "phone_count": phone_cnt,
                        "owner_login_id": acct.login_id if acct else "",
                        "credential_version": acct.credential_version if acct else 0,
                        "server_time": time.time(),
                    })
                    return

                if path == "/api/bridge/catalog":
                    try:
                        since = float(params.get("since", ["0"])[0] or 0.0)
                    except ValueError:
                        since = 0.0
                    catalog = db.export_bridge_catalog(since=since)
                    self._send_json(200, {"ok": True, **catalog})
                    return

                if path == "/api/bridge/download":
                    raw_id = params.get("id", [""])[0]
                    try:
                        doc_id = int(raw_id)
                    except ValueError:
                        self._send_json(400, {"ok": False, "message": "Invalid document id."})
                        return
                    row = db.get_document_row(doc_id)
                    if not row:
                        self._send_json(404, {"ok": False, "message": "Document not found in RecallDesk index."})
                        return
                    file_path = Path(row["path"])
                    if not file_path.is_file():
                        self._send_json(404, {"ok": False, "message": "File missing on PC disk."})
                        return
                    data = file_path.read_bytes()
                    safe_fname = urllib.parse.quote(file_path.name)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{safe_fname}")
                    self.send_header("Content-Length", str(len(data)))
                    self._send_cors()
                    self.end_headers()
                    self.wfile.write(data)
                    return

                host_hdr = (
                    self.headers.get("X-Forwarded-Host")
                    or self.headers.get("Host")
                    or f"{get_lan_ip()}:{server_ref.port}"
                )
                proto = self.headers.get("X-Forwarded-Proto") or ("https" if ".ts.net" in host_hdr else "http")
                if path == "/mobile-setup":
                    save_ep = f"{proto}://{host_hdr}/save"
                    setup_html = (
                        _MOBILE_SETUP_HTML.replace("{{TOKEN_Q}}", tok_q)
                        .replace("{{TOKEN}}", html.escape(expected_token))
                        .replace("{{SAVE_ENDPOINT}}", html.escape(save_ep))
                    )
                    self._send_bytes(
                        200,
                        "text/html; charset=utf-8",
                        setup_html.encode("utf-8"),
                        auth_cookie=expected_token,
                    )
                    return

                raw_url = params.get("url", [""])[0]
                raw_text = params.get("text", [""])[0]
                raw_title = params.get("title", [""])[0]
                raw_note = params.get("note", [""])[0]
                autosave = params.get("autosave", [""])[0] == "1"

                combined_prefill = "\n".join(p for p in (raw_url, raw_text) if p).strip()
                status_msg = params.get("msg", [""])[0]
                status_is_err = False

                if autosave and combined_prefill:
                    try:
                        _kind, saved_title, fetch_note = save_shared_payload(
                            db,
                            raw_url_or_text=combined_prefill,
                            note=raw_note,
                            browser_title=raw_title,
                            notes_dir=notes_dir,
                        )
                        if on_saved:
                            on_saved(saved_title)
                        status_msg = f"✓ Saved '{saved_title}' ({fetch_note})"
                        combined_prefill = ""
                        raw_title = ""
                        raw_note = ""
                    except Exception as exc:
                        status_msg = f"Error: {exc}"
                        status_is_err = True

                status_cls = "msg err" if status_is_err else "msg"
                status_block = f'<div class="{status_cls}">{html.escape(status_msg)}</div>' if status_msg else ""
                body = (
                    _SHARE_HTML.replace("{{PREFILL_URL}}", html.escape(combined_prefill))
                    .replace("{{PREFILL_TITLE}}", html.escape(raw_title))
                    .replace("{{PREFILL_NOTE}}", html.escape(raw_note))
                    .replace("{{STATUS_BLOCK}}", status_block)
                    .replace("{{TOKEN}}", html.escape(expected_token))
                    .replace("{{TOKEN_Q}}", tok_q)
                    .replace("{{TOKEN_JS}}", json.dumps(expected_token))
                )
                self._send_bytes(
                    200,
                    "text/html; charset=utf-8",
                    body.encode("utf-8"),
                    auth_cookie=expected_token,
                )

            def do_POST(self):  # noqa: N802
                parsed_post = urllib.parse.urlsplit(self.path)
                post_path = parsed_post.path
                post_params = urllib.parse.parse_qs(parsed_post.query)
                try:
                    raw_len = int(self.headers.get("Content-Length", "0") or 0)
                except ValueError:
                    raw_len = 0

                header_token = self.headers.get("X-RecallDesk-Token", "")
                query_token = post_params.get("token", [""])[0]
                cookie_token = _extract_request_token(self, post_path, post_params)

                if post_path == "/api/bridge/handover":
                    client_ip = str(self.client_address[0] if self.client_address else "")
                    if client_ip not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                        self._send_json(403, {"ok": False, "message": "Handover is local-only."})
                        return
                    if not is_authorized(header_token or query_token or cookie_token):
                        self._send_json(403, {"ok": False, "message": "Unauthorized handover request."})
                        return
                    self._send_json(200, {"ok": True, "message": "Handing over port to RecallDesk GUI."})
                    if server_ref.on_handover is not None:
                        threading.Thread(target=server_ref.on_handover, daemon=True).start()
                    return

                if post_path == "/api/bridge/login":
                    if raw_len > 32_768:
                        self._send_json(413, {"ok": False, "message": "Login payload exceeds 32 KB limit."})
                        return
                    raw_json = self.rfile.read(max(0, raw_len)).decode("utf-8", errors="ignore")
                    try:
                        payload = json.loads(raw_json or "{}")
                    except json.JSONDecodeError:
                        self._send_json(400, {"ok": False, "message": "Invalid JSON payload."})
                        return
                    if not isinstance(payload, dict):
                        self._send_json(400, {"ok": False, "message": "JSON body must be an object."})
                        return
                    raw_tok_val = payload.get("token")
                    body_tok = str(raw_tok_val if raw_tok_val is not None else (header_token or query_token or cookie_token or ""))
                    if not is_authorized(body_tok):
                        self._send_json(403, {"ok": False, "message": "Unauthorized: invalid RecallDesk token."})
                        return

                    client_ip = str(self.client_address[0] if self.client_address else "unknown")
                    now_ts = time.time()
                    with server_ref._login_lock:
                        recent_fails = [
                            t for t in server_ref._login_failures.get(client_ip, []) if now_ts - t < 60.0
                        ]
                        if len(recent_fails) >= 5:
                            server_ref._login_failures[client_ip] = recent_fails
                            self._send_json(429, {"ok": False, "message": "Too many failed login attempts. Try again in 60s."})
                            return
                        # Reserve attempt slot before PBKDF2 to prevent concurrent race bypass
                        recent_fails.append(now_ts)
                        server_ref._login_failures[client_ip] = recent_fails

                    login_id = str(payload.get("login_id") or "")
                    password = str(payload.get("password") or "")
                    auth_res = authenticate_local_account(db, login_id, password, unlock_session=False)
                    if not auth_res.ok:
                        self._send_json(401, {"ok": False, "message": auth_res.reason})
                        return

                    with server_ref._login_lock:
                        server_ref._login_failures.pop(client_ip, None)
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "login_id": auth_res.login_id,
                            "salt_b64": auth_res.salt_b64,
                            "verifier_b64": auth_res.verifier_b64,
                            "iterations": auth_res.iterations,
                            "credential_version": auth_res.credential_version,
                            "pc_name": socket.gethostname(),
                        },
                    )
                    return

                if post_path == "/api/bridge/upload":
                    if not is_authorized(header_token or query_token or cookie_token):
                        self._send_json(403, {"ok": False, "message": "Unauthorized: invalid RecallDesk token."})
                        return
                    if raw_len <= 0 or raw_len > MAX_BRIDGE_UPLOAD_BYTES:
                        self._send_json(413, {"ok": False, "message": "Upload size invalid or exceeds 200 MB limit."})
                        return
                    raw_file_bytes = self.rfile.read(raw_len)
                    raw_fname = urllib.parse.unquote(self.headers.get("X-Filename") or post_params.get("filename", ["phone_file.bin"])[0])
                    cat_hint = urllib.parse.unquote(self.headers.get("X-Category") or post_params.get("category", [""])[0])
                    try:
                        saved_path, desc = save_uploaded_file_from_bridge(
                            db,
                            filename=raw_fname,
                            raw_bytes=raw_file_bytes,
                            category_hint=cat_hint,
                        )
                        if on_saved:
                            on_saved(f"Phone file: {saved_path.name}")
                        self._send_json(200, {
                            "ok": True,
                            "path": str(saved_path),
                            "filename": saved_path.name,
                            "description": desc,
                            "message": f"Uploaded to PC: {saved_path}",
                        })
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "message": str(exc)})
                    return

                if post_path == "/api/bridge/push-phone-index":
                    if raw_len <= 0 or raw_len > MAX_BRIDGE_CATALOG_BYTES:
                        self._send_json(413, {"ok": False, "message": "Payload empty or exceeds 16 MB."})
                        return
                    raw_json = self.rfile.read(raw_len).decode("utf-8", errors="ignore")
                    try:
                        payload = json.loads(raw_json or "{}")
                    except json.JSONDecodeError:
                        self._send_json(400, {"ok": False, "message": "Invalid JSON payload."})
                        return
                    body_tok = str(payload.get("token") or header_token or query_token or cookie_token or "")
                    if not is_authorized(body_tok):
                        self._send_json(403, {"ok": False, "message": "Unauthorized: invalid RecallDesk token."})
                        return
                    dev_id = str(payload.get("device_id") or "android-phone")
                    dev_name = str(payload.get("device_name") or "Galaxy S24 FE")
                    replace_missing = bool(payload.get("replace_missing", False))
                    items = payload.get("items") or []
                    if not isinstance(items, list):
                        self._send_json(400, {"ok": False, "message": "items must be a list."})
                        return
                    stats = db.upsert_mobile_catalog(dev_id, dev_name, items, replace_missing=replace_missing)
                    if on_saved:
                        on_saved(f"Synced {stats['upserted']} items from {dev_name}")
                    self._send_json(200, {"ok": True, **stats})
                    return

                if post_path == "/api/bridge/sync-links":
                    raw_json = self.rfile.read(max(0, min(raw_len, 2_000_000))).decode("utf-8", errors="ignore")
                    try:
                        payload = json.loads(raw_json or "{}")
                    except json.JSONDecodeError:
                        payload = {}
                    body_tok = str(payload.get("token") or header_token or query_token or cookie_token or "")
                    if not is_authorized(body_tok):
                        self._send_json(403, {"ok": False, "message": "Unauthorized: invalid RecallDesk token."})
                        return
                    saved_cnt = 0
                    for lnk in payload.get("links") or []:
                        raw_u = str(lnk.get("url") or lnk.get("text") or "").strip()
                        note = str(lnk.get("note") or lnk.get("user_notes") or "").strip()
                        title = str(lnk.get("title") or "").strip()
                        if raw_u:
                            try:
                                save_shared_payload(db, raw_url_or_text=raw_u, note=note, browser_title=title, notes_dir=notes_dir)
                                saved_cnt += 1
                            except Exception:
                                pass
                    if saved_cnt and on_saved:
                        on_saved(f"Synced {saved_cnt} phone link(s)")
                    cat = db.export_bridge_catalog(limit_docs=0, limit_links=1500)
                    self._send_json(200, {"ok": True, "imported": saved_cnt, "links": cat["links"]})
                    return

                length = max(0, min(raw_len, 250_000))
                raw_body = self.rfile.read(length).decode("utf-8", errors="ignore")
                ctype = (self.headers.get("Content-Type") or "").lower()

                if "application/json" in ctype:
                    try:
                        payload = json.loads(raw_body or "{}")
                    except json.JSONDecodeError:
                        payload = {}
                    body_token = str(payload.get("token") or header_token or query_token or cookie_token or "")
                    if not is_authorized(body_token):
                        self._send_json(403, {"ok": False, "message": "Unauthorized: invalid RecallDesk token."})
                        return

                    raw_url = str(payload.get("url") or payload.get("text") or "")
                    note = str(payload.get("note") or "")
                    b_title = str(payload.get("title") or "")
                    selected = str(payload.get("selected_text") or "")
                    try:
                        kind, title, fetch_note = save_shared_payload(
                            db,
                            raw_url_or_text=raw_url,
                            note=note,
                            browser_title=b_title,
                            selected_text=selected,
                            notes_dir=notes_dir,
                        )
                        if on_saved:
                            on_saved(title)
                        self._send_json(
                            200,
                            {"ok": True, "kind": kind, "title": title, "message": f"Saved '{title}' ({fetch_note})"},
                        )
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "message": str(exc)})
                    return

                form = urllib.parse.parse_qs(raw_body)
                form_token = (form.get("token") or [header_token or query_token or cookie_token])[0]
                if not is_authorized(form_token):
                    self.send_response(403)
                    self.end_headers()
                    return

                raw_url = (form.get("url") or form.get("text") or [""])[0]
                note = (form.get("note") or [""])[0]
                b_title = (form.get("title") or [""])[0]
                try:
                    _kind, title, _fn = save_shared_payload(
                        db,
                        raw_url_or_text=raw_url,
                        note=note,
                        browser_title=b_title,
                        notes_dir=notes_dir,
                    )
                    if on_saved:
                        on_saved(title)
                    msg = f"Saved: {title}"
                except Exception as exc:
                    msg = f"Error: {exc}"
                self.send_response(303)
                self.send_header("Location", "/?" + urllib.parse.urlencode({"token": expected_token, "msg": msg}))
                self.end_headers()

        bind_host = "0.0.0.0" if self.lan_enabled else "127.0.0.1"
        for candidate_port in range(self.port, self.port + 5):
            try:
                self._server = ThreadingHTTPServer((bind_host, candidate_port), Handler)
                self.port = int(self._server.server_port)
                break
            except OSError:
                self._server = None
        if self._server is None:
            return False

        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
