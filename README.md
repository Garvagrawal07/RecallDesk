# RecallDesk

**Local-first desktop workspace for searching your documents, saved YouTube Shorts, Instagram Reels, LinkedIn posts, and WhatsApp links — in milliseconds.**

## Highlights
- **Automatic Document Indexing & Summaries:** Watches your selected folders (`Downloads` and `Documents` by default, customizable anytime) and extracts text + summaries + topic keywords from `.pdf`, `.docx`, `.pptx`, `.epub`, `.xlsx`/`.xlsm`, `.html`, `.txt`, `.md`, `.csv`, `.json`, and code files.
- **Reels, Shorts & LinkedIn Capture:**
  - Paste any link or mobile Share message via **`+ Add Link / Reel`** (`Ctrl+L`).
  - Automatically fetches YouTube titles & spoken transcripts, public OpenGraph descriptions, and lets you edit/enrich any Instagram or LinkedIn summary anytime via **`Edit`**.
  - Includes a token-protected **Browser Bookmarklet**, optional **Phone Wi-Fi Share page**, and **`inbox_links/`** drop folder.
- **WhatsApp Chat Link Importer:** Click **`Import WhatsApp…`** and select any exported `.txt` or `.zip` WhatsApp chat (`Export Chat → Without Media`) to pull all shared links along with sender, date, and message context.
- **Instant SQLite FTS5 Search:** Sub-50ms ranked search with Porter stemming, column sorting, Dark & Light themes, smooth auto-hiding navigation rail, and a `1/4`-width Preview Inspector.

## Running From Source
```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -e ".[dev]"
.\.venv\Scripts\python.exe -m doc_finder.app
```

## Building a Standalone Windows `.exe` for Public Distribution
```powershell
.\packaging\build_exe.ps1
```
Output executable: `dist\RecallDesk.exe` (stores user data safely in `%LOCALAPPDATA%\RecallDesk`).

## Privacy & Security
See [PRIVACY.md](PRIVACY.md) and [LICENSE](LICENSE).
