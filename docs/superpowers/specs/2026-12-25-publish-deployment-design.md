# RecallDesk & RecallMobile — Friend Release (`Publish`) Design Spec

**Date:** 2026-12-25  
**Target Bundle Directory:** `D:\Dev\apps\doc-finder\Publish\`  
**Architecture Mode:** Option 1 — Privacy-First Local + User's Own Cloud Folder Hybrid (Zero Central Data Server)  
**Account Model:** Self-Signup Login ID & Password on first launch (`B`)

---

## 1. Goals & Non-Goals

### Goals
1. Package **RecallDesk (Windows x64)** and **RecallMobile (Android APK)** into a clean, friend-ready distribution folder at `D:\Dev\apps\doc-finder\Publish\`.
2. Add **self-signup Login ID & Password authentication** on Desktop and Mobile with salted PBKDF2-HMAC verification, optional "Stay signed in" convenience, and encrypted/token-gated cross-device verification.
3. Make **User's Own Local Cloud Folder integration** (Google Drive, OneDrive, Dropbox, or any custom synced directory) explicit and one-click configurable in Settings so all user files and backups remain private inside the user's own cloud.
4. Add an in-app **Send Feedback** workflow on both Desktop and Mobile that captures category, description, app version, and sanitized bridge diagnostics (never documents, passwords, or pairing tokens).
5. Deliver a comprehensive, beginner-friendly **`USER_AND_WORKING_GUIDE.pdf`** (plus Markdown + 60-second `00_START_HERE.txt`) explaining installation, login, pairing, 24h no-VPN sync, direct sharing, local vs. own-cloud architecture, and feedback submission.

### Non-Goals
- No central cloud database, central file storage, or user telemetry server (zero third-party data custody).
- Never bundle `private_keys/` or license-key signing scripts inside `Publish/`.

---

## 2. Architecture Overview (Local-First + User's Own Cloud)

```text
+-------------------------------------------------------------------+
|  FRIEND'S WINDOWS PC (Private Personal Vault & Sync Server)       |
|  - Local SQLite DB (%LOCALAPPDATA%\RecallDesk\recalldesk.db)      |
|  - Salted PBKDF2-HMAC Login ID + Password (users table)           |
|  - LAN Server (:8765) + Cloudflare Quick Tunnel (*.trycloudflare) |
|  - AES-256-GCM encrypted URL beacon via ntfy.sh (URL only)        |
|  - Optional Own Cloud Folder: Google Drive / OneDrive / Custom    |
+---------------------------------+---------------------------------+
                                  |
         Paired via 96-bit Token + Login ID & Password
         (LAN Wi-Fi when home; HTTPS Quick Tunnel away)
                                  v
+-------------------------------------------------------------------+
|  FRIEND'S ANDROID PHONE (RecallMobile APK)                        |
|  - Local Search DB + Android Share Sheet Receiver (Reels/PDFs)    |
|  - First-launch Login Gate (Create Local Account OR Pair w/ PC)   |
|  - Offline Cached PBKDF2 Verifier + Auto Background Bridge Sync   |
|  - 1-Tap Feedback Share Sheet (WhatsApp / Email / File)           |
+-------------------------------------------------------------------+
```

### Privacy Guarantee
- Documents, WhatsApp exports, PDFs, Reels metadata, and notes stay strictly on the user's own PC, phone, and optionally **their own** Google Drive / OneDrive / Dropbox folder.
- No developer server ever receives user files, passwords, or pairing tokens.

---

## 3. Minimal UI & Component Design

### A. Desktop Login Gate & Account Controls (`src/doc_finder/auth.py`, `ui.py`)
Minimal modal card centered on the existing RecallDesk surface palette:

```text
+----------------------------------------------------+
|  [R]  RecallDesk                                   |
|       Sign in to your local workspace              |
|                                                    |
|  Login ID                                          |
|  [ garv_desk                                     ] |
|                                                    |
|  Password                                          |
|  [ ******************                            ] |
|                                                    |
|  [x] Keep me signed in on this PC                  |
|                                                    |
|  [ Create Account ]              [   Sign In   ]   |
+----------------------------------------------------+
```

- **First launch (no users in DB):** Shows **Create Account** view (`Login ID`, `Password`, `Confirm Password`, `[x] Keep me signed in`). Generates and displays a one-time offline **16-char Recovery Key (`REC-XXXX-XXXX-XXXX-XXXX`)** (hashed alongside the password) so forgotten passwords can be reset offline without wiping indexed files. If existing documents/links exist from a pre-account install, binds them to the created workspace seamlessly.
- **Vault Scope:** Single personal local vault per Windows user profile (`%LOCALAPPDATA%\RecallDesk\recalldesk.db`), gated by the owner's `login_id`. Supports **Lock App** (locks UI while keeping `--bridge-daemon` running for 24h mobile sync) and **Sign Out & Stop Sync** (locks UI and stops `--bridge-daemon` for shared-PC privacy).
- **Crypto:** `hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_16_bytes, 200_000)` verified with `hmac.compare_digest`.
- **Login ID rules:** Normalized lowercase (`a-z0-9_.-`, 3–32 chars); password >= 6 chars.
- **Settings -> Account & Trial:** Shows active `Login ID`, **Change Password**, **View/Regenerate Recovery Key**, **Lock App**, **Sign Out & Stop Sync**, plus existing 14-day trial / Device ID (`RDK-...`) / 25-char key activation.
- **Headless CLI / Daemon (`--bridge-daemon`, `--index-once`, `--search`):** Runs non-interactively once an active account exists (unless explicitly stopped by **Sign Out & Stop Sync**).

### B. Cross-Device Login & Bridge Verification (`share_server.py`, `BridgeClient.kt`)
- All `/api/bridge/*` routes continue requiring the **96-bit `X-RecallDesk-Token`** pairing secret so Cloudflare Quick Tunnels never expose password verification to the public internet.
- **New Endpoint — `POST /api/bridge/login`:**
  - Requires valid pairing token (`X-RecallDesk-Token` or payload `token`), `login_id`, and `password`.
  - Rate-limited: max **5 failed attempts per 60 seconds** per client IP (returns HTTP `429`).
  - On match, returns `{ "ok": true, "login_id": "...", "salt_b64": "...", "verifier_b64": "...", "pc_name": "..." }` so RecallMobile stores the matching salted verifier for offline launches.
- **`GET /api/bridge/status`:** Includes `owner_login_id` alongside counts & tunnel URL.

### C. Android Login Gate (`RecallMobile` — `MainActivity.kt`, `AuthManager.kt`)
Minimal two-tab Material card matching RecallMobile's light/dark theme:

```text
+--------------------------------------------+
|  [R]  RecallMobile                         |
|                                            |
|  [ Pair & Sign In ]  |  [ Create Local ]   |
|  ----------------------------------------  |
|  Pairing Link / QR Paste                   |
|  [ https://...?token=...&lan=...         ] |
|  Login ID                                  |
|  [ garv_desk                             ] |
|  Password                                  |
|  [ ******************                    ] |
|  [x] Remember me on this phone             |
|                                            |
|  [        Sign In & Connect PC         ]   |
+--------------------------------------------+
```

- **Friends setting up PC first:** Pick **Pair & Sign In**, scan/paste PC pairing link + enter PC Login ID & Password -> authenticates over `/api/bridge/login` (using pairing token + credentials) and pairs + signs in + caches PBKDF2 verifier in one step.
- **Friends starting on Phone:** Pick **Create Local**, create Login ID & Password locally (salted PBKDF2-HMAC via Android `SecretKeyFactory`), then pair PC later in Settings (**Pair & Verify PC Account**, which verifies PC credentials cleanly without erasing phone files). On subsequent background syncs, `/api/bridge/status` includes `credential_version` so a PC password change prompts fresh verification cleanly.
- **Settings -> Account:** Shows `Login ID`, **Change Password**, and **Lock / Sign Out**.

### D. User's Own Cloud Folder Picker (`cloud_backup.py`, `ui.py`)
Added cleanly inside existing Settings modal under **Own Cloud Folder & Backups**:
- Displays detected or chosen folder path (Google Drive, OneDrive, Dropbox, or custom local synced directory) + last backup timestamp.
- Minimal 3-button row: **`Choose Cloud Folder...`** | **`Back Up Now`** | **`Restore...`** + toggle **`Enable Automatic Own-Cloud Backups`**.
- Reuses existing `cloud_backup_dir` and `cloud_backup_enabled` settings in `resolve_cloud_backup_dir(db)` without uploading anything to external servers.

### E. In-App Send Feedback (`feedback.py`, `ui.py`, `MainActivity.kt`)
Minimal modal / bottom sheet triggered from Sidebar / Settings (`Send Feedback`):
- Fields: **Category** (`Bug Report`, `Feature Idea`, `Sync / Reel Issue`, `UI / UX`), **Summary**, **Details**, checkbox **`Attach sanitized diagnostics (versions, OS, counts — no files or passwords)`**.
- **Desktop Actions:** Builds timestamped archive `%LOCALAPPDATA%\RecallDesk\feedback\RecallDesk_Feedback_<login_id>_<YYYYMMDD_HHMMSS>.zip` and provides 1-click **`Copy Summary`**, **`Open Feedback Folder`**, and **`Open Email Draft`** (`mailto:?subject=...&body=...`, with no hardcoded personal email/URL).
- **Mobile Action:** Generates sanitized feedback summary text (plus optional `.txt` diagnostics file) and opens Android's **System Share Sheet** (`Intent.ACTION_SEND`) for 1-tap direct sharing via WhatsApp, Gmail, or Telegram.
- **Direct Feedback Model:** Zero hardcoded developer email/server; friends send their feedback summary/ZIP or Day-15 Device ID directly to the distributor.

---

## 4. `Publish` Folder Layout & Documentation

**Location:** `D:\Dev\apps\doc-finder\Publish\` (ignored by `.gitignore`; generated reproducibly by `packaging\build_publish.ps1`).

```text
Publish\
├── 00_START_HERE.txt                   (60-second setup checklist)
├── USER_AND_WORKING_GUIDE.pdf          (Full formatted user & architecture manual)
├── USER_AND_WORKING_GUIDE.md           (Markdown reference)
├── SHA256_CHECKSUMS.txt                (Combined SHA-256 verification)
├── Windows\
│   ├── RecallDesk.exe                  (PyInstaller Win64 binary w/ version_info.txt; SmartScreen steps in Guide)
│   ├── tools\
│   │   └── cloudflared.exe             (Bundled Cloudflare Tunnel binary for out-of-the-box 24h sync)
│   └── Create_Desktop_Shortcut.cmd     (Optional 1-click shortcut installer)
├── Android\
│   └── RecallMobile-v1.0.0.apk         (Release-signed APK via persistent keystore outside Publish\)
└── RecallDesk-Friends-Release-v1.0.0.zip  (Single-archive mirror for easy sharing)
```

---

## 5. Verification Plan
1. **Desktop unit & integration tests:** New auth, rate-limited `/api/bridge/login`, feedback zip sanitization, and cloud-folder setting tests alongside existing `tests\test_doc_finder.py` (`pytest`).
2. **Android unit tests & Release APK build:** Kotlin `AuthManager` PBKDF2 + `BridgeClient` login & pairing tests (`gradle testDebugUnitTest assembleRelease --no-daemon`), signed with persistent release keystore stored in `private_keys/` (never inside `Publish/` or git).
3. **Packaged Smoke Tests:** Verify built `Publish\Windows\RecallDesk.exe --search ...` and `Publish\Android\RecallMobile-v1.0.0.apk` integrity + checksums + ADB smoke install check + PDF readability (`read_file` visual check on generated `USER_AND_WORKING_GUIDE.pdf`).
