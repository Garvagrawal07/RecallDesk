"""Render USER_AND_WORKING_GUIDE.md -> USER_AND_WORKING_GUIDE.pdf using Edge Headless."""

from __future__ import annotations

import argparse
import html
import shutil
import subprocess
import tempfile
from pathlib import Path

_EDGE_CANDIDATES = (
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
)

GUIDE_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>RecallDesk &amp; RecallMobile — User &amp; Working Guide</title>
<style>
  @page {
    size: A4;
    margin: 16mm 15mm 16mm 15mm;
  }
  * { box-sizing: border-box; }
  body {
    font-family: "Segoe UI", -apple-system, BlinkMacSystemFont, sans-serif;
    color: #0f172a;
    background: #ffffff;
    font-size: 10.5pt;
    line-height: 1.52;
    margin: 0;
  }
  .hero {
    background: linear-gradient(135deg, #0b1120 0%, #1e3a8a 100%);
    color: #f8fafc;
    padding: 26px 28px;
    border-radius: 12px;
    margin-bottom: 20px;
  }
  .hero .badge {
    display: inline-block;
    background: rgba(59, 130, 246, 0.25);
    border: 1px solid rgba(147, 197, 253, 0.45);
    color: #bfdbfe;
    font-size: 8.5pt;
    font-weight: 700;
    letter-spacing: 0.08em;
    padding: 3px 10px;
    border-radius: 999px;
    text-transform: uppercase;
    margin-bottom: 10px;
  }
  .hero h1 {
    margin: 0 0 6px 0;
    font-size: 21pt;
    font-weight: 700;
    letter-spacing: -0.02em;
  }
  .hero p {
    margin: 0;
    color: #cbd5e1;
    font-size: 10.5pt;
  }
  h2 {
    color: #1e3a8a;
    font-size: 13.5pt;
    border-bottom: 2px solid #e2e8f0;
    padding-bottom: 4px;
    margin: 20px 0 10px 0;
    page-break-after: avoid;
  }
  h3 {
    color: #0f172a;
    font-size: 11pt;
    margin: 12px 0 6px 0;
    page-break-after: avoid;
  }
  p { margin: 0 0 8px 0; }
  ul, ol { margin: 0 0 10px 0; padding-left: 20px; }
  li { margin-bottom: 4px; }
  code {
    font-family: Consolas, "Cascadia Mono", monospace;
    background: #f1f5f9;
    color: #1e293b;
    padding: 1px 5px;
    border-radius: 4px;
    font-size: 9.2pt;
  }
  .card {
    background: #f8fafc;
    border: 1px solid #cbd5e1;
    border-radius: 10px;
    padding: 12px 15px;
    margin: 10px 0 14px 0;
    page-break-inside: avoid;
  }
  .callout-info {
    background: #eff6ff;
    border-left: 4px solid #2563eb;
    padding: 10px 14px;
    border-radius: 6px;
    margin: 10px 0 14px 0;
    page-break-inside: avoid;
  }
  .callout-warn {
    background: #fffbeb;
    border-left: 4px solid #d97706;
    padding: 10px 14px;
    border-radius: 6px;
    margin: 10px 0 14px 0;
    page-break-inside: avoid;
  }
  table {
    width: 100%;
    border-collapse: collapse;
    margin: 10px 0 14px 0;
    font-size: 9.5pt;
    page-break-inside: avoid;
  }
  th {
    background: #1e293b;
    color: #ffffff;
    text-align: left;
    padding: 7px 10px;
    font-weight: 600;
  }
  td {
    border: 1px solid #cbd5e1;
    padding: 7px 10px;
    vertical-align: top;
  }
  tr:nth-child(even) td { background: #f8fafc; }
  .arch-box {
    border: 1px solid #cbd5e1;
    border-radius: 10px;
    padding: 12px;
    background: #ffffff;
    margin: 10px 0 14px 0;
    text-align: center;
    page-break-inside: avoid;
  }
  .grid2 {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 12px;
    margin: 10px 0;
    page-break-inside: avoid;
  }
  .page-break { page-break-before: always; }
</style>
</head>
<body>

<div class="hero">
  <div class="badge">Friends Release v1.0.0 &bull; Windows x64 + Android APK</div>
  <h1>RecallDesk &amp; RecallMobile User Guide</h1>
  <p>Private, local-first search &amp; sync across your PC files, WhatsApp links, Instagram Reels, YouTube Shorts, and LinkedIn posts.</p>
</div>

<h2>1. How It Works &amp; Cloud Privacy Model</h2>
<p><strong>No central cloud server is required.</strong> Your documents, saved Reels, notes, and login credentials stay strictly inside your own devices—giving you privacy, zero subscription servers, and full speed offline.</p>

<div class="arch-box">
  <svg width="640" height="155" viewBox="0 0 640 155" xmlns="http://www.w3.org/2000/svg">
    <rect x="8" y="14" width="215" height="126" rx="10" fill="#eff6ff" stroke="#2563eb" stroke-width="1.6"/>
    <text x="115" y="38" text-anchor="middle" font-size="12" font-weight="700" fill="#1e3a8a">Your Windows PC Vault</text>
    <text x="115" y="57" text-anchor="middle" font-size="10" fill="#334155">Local SQLite + PBKDF2 Auth</text>
    <text x="115" y="74" text-anchor="middle" font-size="10" fill="#334155">PDF, Office, Images, Video, Links</text>
    <text x="115" y="92" text-anchor="middle" font-size="10" fill="#334155">LAN (:8765) + Cloudflared HTTPS</text>
    <text x="115" y="114" text-anchor="middle" font-size="9.5" font-weight="600" fill="#047857">Optional: Your Own Drive / OneDrive</text>

    <line x1="228" y1="62" x2="408" y2="62" stroke="#2563eb" stroke-width="2"/>
    <polygon points="408,57 418,62 408,67" fill="#2563eb"/>
    <polygon points="232,57 222,62 232,67" fill="#2563eb"/>
    <text x="320" y="50" text-anchor="middle" font-size="10" font-weight="700" fill="#1e3a8a">24h Bidirectional Sync</text>
    <text x="320" y="80" text-anchor="middle" font-size="9" fill="#475569">96-bit Pairing Token + Login ID</text>
    <text x="320" y="96" text-anchor="middle" font-size="9" fill="#475569">AES-256-GCM Encrypted Discovery</text>
    <text x="320" y="112" text-anchor="middle" font-size="9" fill="#475569">(Zero Central Data Storage)</text>

    <rect x="420" y="14" width="212" height="126" rx="10" fill="#f8fafc" stroke="#0f172a" stroke-width="1.6"/>
    <text x="526" y="38" text-anchor="middle" font-size="12" font-weight="700" fill="#0f172a">Your Android Phone</text>
    <text x="526" y="57" text-anchor="middle" font-size="10" fill="#334155">RecallMobile APK (Share Sheet)</text>
    <text x="526" y="74" text-anchor="middle" font-size="10" fill="#334155">Offline Search + Voice Query</text>
    <text x="526" y="92" text-anchor="middle" font-size="10" fill="#334155">Direct Reel / PDF Capture</text>
    <text x="526" y="114" text-anchor="middle" font-size="9.5" font-weight="600" fill="#2563eb">15-min Auto Queue &amp; Sync</text>
  </svg>
</div>

<table>
  <tr><th>Storage / Sync Layer</th><th>Where Data Goes</th><th>Who Controls It</th></tr>
  <tr><td><strong>Local Vault (Default)</strong></td><td>PC <code>%LOCALAPPDATA%\RecallDesk\</code> &amp; Android private DB</td><td>Only you (100% offline &amp; private)</td></tr>
  <tr><td><strong>Own Cloud Backup (Optional)</strong></td><td>Your own Google Drive, OneDrive, or Dropbox folder</td><td>Your personal cloud account only</td></tr>
  <tr><td><strong>24h Anywhere Tunnel</strong></td><td>Encrypted tunnel directly between your PC and phone</td><td>Your pairing secret + Login ID &amp; Password</td></tr>
</table>

<h2>2. Installing RecallDesk on Windows</h2>
<ol>
  <li>Copy the entire <code>Publish\Windows\</code> folder to a permanent path (e.g. <code>C:\Apps\RecallDesk\</code>). Keep <code>tools\cloudflared.exe</code> next to <code>RecallDesk.exe</code> so 24h remote sync works automatically.</li>
  <li><em>(Optional)</em> Run <code>Create_Desktop_Shortcut.cmd</code> to add Desktop &amp; Start Menu icons.</li>
  <li>Double-click <code>RecallDesk.exe</code>. If Windows SmartScreen appears, click <strong>More info &rarr; Run anyway</strong>.</li>
  <li><strong>Create Your Login ID &amp; Password:</strong> Pick a <code>Login ID</code> (3–32 chars) and password (min 6 chars). Save the one-time <strong>Recovery Key (<code>REC-XXXX-XXXX-XXXX-XXXX</code>)</strong> displayed after signup.</li>
  <li>Open <strong>Settings &amp; theme</strong> to choose only the folders/drives you want indexed and optionally select your personal Google Drive / OneDrive folder under <strong>Choose Cloud Folder…</strong>.</li>
</ol>

<div class="callout-warn">
  <strong>Important:</strong> Keep your <code>REC-XXXX-XXXX-XXXX-XXXX</code> Recovery Key safe! Because RecallDesk has no central server, it is the only way to reset a forgotten local password without losing workspace access.
</div>

<div class="page-break"></div>

<h2>3. Installing &amp; Pairing RecallMobile on Android</h2>
<ol>
  <li>Transfer <code>Publish\Android\RecallMobile-v1.0.0.apk</code> to your Android phone and tap to install (enable <em>Install unknown apps</em> if prompted).</li>
  <li>Open <strong>RecallMobile</strong>. On the Login screen choose:
    <ul>
      <li><strong>Pair &amp; Sign In (Recommended):</strong> Open <strong>Phone &amp; Sync Setup…</strong> on your PC, copy the Pairing Link (with <code>?token=...</code>), paste it in RecallMobile, enter the <strong>exact same Login ID &amp; Password</strong> from your PC, and tap <strong>Sign In &amp; Connect PC</strong>.</li>
      <li><strong>Create Local:</strong> Create a phone-only account first and link your PC later inside Bridge Settings.</li>
    </ul>
  </li>
  <li>Inside <strong>Settings</strong> &rarr; <strong>24h Bridge Setup</strong>, tap <strong>Allow Unrestricted Battery</strong> so Android keeps background 15-minute sync active even over cellular 4G/5G.</li>
</ol>

<h2>4. Daily Features &amp; Controls</h2>
<div class="grid2">
  <div class="card">
    <h3>Direct Sharing (Reels, Shorts, PDFs)</h3>
    <p>In Instagram, YouTube, LinkedIn, Chrome, or Files, tap <strong>Share &rarr; RecallMobile</strong>. RecallMobile extracts captions, metadata, and previews immediately and syncs to your PC.</p>
  </div>
  <div class="card">
    <h3>WhatsApp Link Import</h3>
    <p>Export any WhatsApp chat (Without Media) as <code>.txt</code> or <code>.zip</code>, click <strong>Import WhatsApp chat</strong> on PC, and RecallDesk indexes every shared link with clean metadata.</p>
  </div>
  <div class="card">
    <h3>Lock App vs. Sign Out &amp; Stop Sync</h3>
    <p><strong>Lock App</strong> hides your PC window while keeping 24h mobile sync live. <strong>Sign Out &amp; Stop Sync</strong> locks RecallDesk and stops the background server (best for shared PCs).</p>
  </div>
  <div class="card">
    <h3>14-Day Trial &amp; Short Key</h3>
    <p>Full features run unlocked for 14 days. Afterward, copy your PC's <code>RDK-XXXX-XXXX-XXXX-XXXX</code> Device ID in Settings and request your short 25-character key.</p>
  </div>
</div>

<h2>5. Sending Direct Feedback</h2>
<div class="callout-info">
  <ul>
    <li><strong>Windows PC:</strong> Click <strong>Send feedback</strong> (sidebar bottom-left) &rarr; pick category, type details &rarr; click <strong>Save Feedback ZIP</strong> or <strong>Copy Summary</strong>, then send the summary/ZIP directly via WhatsApp or Email.</li>
    <li><strong>Android Phone:</strong> Open <strong>Settings &rarr; Send Feedback</strong> &rarr; tap <strong>Share Feedback</strong> to open Android's share sheet and send directly in 1 tap.</li>
    <li><em>Privacy check:</em> Feedback never includes your documents, saved links, passwords, Recovery Key, or pairing token.</li>
  </ul>
</div>

<h2>6. Quick Troubleshooting</h2>
<table>
  <tr><th>Symptom</th><th>Solution</th></tr>
  <tr><td>Phone cannot reach PC on home Wi-Fi</td><td>In RecallDesk <strong>Phone &amp; Sync Setup…</strong>, click <strong>Enable LAN / Firewall Port 8765</strong> and accept the UAC prompt. Ensure PC and Phone are on the same router (not Guest Wi-Fi).</td></tr>
  <tr><td>24h remote sync off when away from home</td><td>Ensure <code>tools\cloudflared.exe</code> sits beside <code>RecallDesk.exe</code>, <strong>Remote Anywhere Sync</strong> is ON, and close PC window cleanly via <strong>X</strong> (or Lock App) instead of <em>Sign Out &amp; Stop Sync</em>.</td></tr>
  <tr><td>Instagram / Link shows bare title</td><td>Select item &rarr; <code>⋯</code> menu &rarr; <strong>Re-fetch Link Details</strong> or <strong>Refresh Incomplete Links</strong>.</td></tr>
  <tr><td>Forgot password</td><td>Click <strong>Forgot / Recover</strong> on login screen and enter your <code>REC-XXXX-XXXX-XXXX-XXXX</code> key.</td></tr>
</table>

<p style="margin-top:16px; color:#64748b; font-size:9pt; text-align:center;">RecallDesk v1.0.0 &bull; Verify file integrity anytime using <code>SHA256_CHECKSUMS.txt</code>.</p>
</body>
</html>
"""


def find_edge_exe() -> Path | None:
    on_path = shutil.which("msedge")
    if on_path:
        return Path(on_path)
    for cand in _EDGE_CANDIDATES:
        if cand.is_file():
            return cand
    return None


def build_guide_pdf(output_pdf: Path) -> Path:
    edge = find_edge_exe()
    if edge is None:
        raise FileNotFoundError("Microsoft Edge (msedge.exe) is required to render USER_AND_WORKING_GUIDE.pdf")

    output_pdf.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="recall_guide_") as tmp:
        html_path = Path(tmp) / "guide.html"
        html_path.write_text(GUIDE_HTML, encoding="utf-8")
        res = subprocess.run(
            [
                str(edge),
                "--headless",
                "--disable-gpu",
                "--no-sandbox",
                "--print-to-pdf-no-header",
                "--no-pdf-header-footer",
                f"--print-to-pdf={output_pdf}",
                html_path.as_uri(),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if res.returncode != 0 or not output_pdf.is_file() or output_pdf.stat().st_size < 10_000:
            raise RuntimeError(
                f"Edge PDF generation failed (rc={res.returncode}): {html.escape(res.stderr or res.stdout)}"
            )
    return output_pdf


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate RecallDesk USER_AND_WORKING_GUIDE.pdf")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "Publish" / "USER_AND_WORKING_GUIDE.pdf",
    )
    args = parser.parse_args()
    out = build_guide_pdf(args.output)
    print(f"Generated PDF guide: {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
