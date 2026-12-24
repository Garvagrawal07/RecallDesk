# Privacy & Security Model — RecallDesk

RecallDesk is designed as a **local-first** desktop application for personal and professional use:

- **100% Local Storage:** All indexed text, summaries, notes, and saved links are stored locally on your device in SQLite (`%LOCALAPPDATA%\RecallDesk` on Windows, `~/.local/share/RecallDesk` on Linux, `~/Library/Application Support/RecallDesk` on macOS). Nothing is uploaded to any cloud server or telemetry service.
- **Remote Link Fetching (Opt-in per link):** Network requests occur *only* when you explicitly save a URL (via `+ Add Link`, Share endpoint, or WhatsApp import) to retrieve public metadata or YouTube transcripts. Private, loopback, and link-local IP addresses are blocked (SSRF protection).
- **Local Share Endpoint:** Bound to `127.0.0.1` (localhost-only) by default and protected by a per-installation secret token (`X-RecallDesk-Token` / `?token=`). Local Wi-Fi (LAN) phone sharing is disabled by default and must be explicitly toggled on in **Share**.
- **Opening Files & Links:** Only `http://` and `https://` links may be opened in the browser; custom URL schemes are blocked.
