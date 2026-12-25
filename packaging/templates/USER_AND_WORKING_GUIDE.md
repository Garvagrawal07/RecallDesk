# RecallDesk & RecallMobile — Complete User & Working Guide (v1.0.0)

Welcome to **RecallDesk** (Windows) and **RecallMobile** (Android) — your private, cross-device **Knowledge, Documents, WhatsApp Links, and Reels/Shorts Search Workspace**.

---

## 1. How the Software Works (Architecture & Privacy)

### Do You Need a Central Cloud? **No.**
RecallDesk + RecallMobile use a **Local-First + User's Own Cloud Hybrid** model:

1. **Your PC Is Your Private Vault & Sync Server:**
   - Every document index, saved Reel/YouTube/LinkedIn link, structured summary, transcript, and user account credential lives locally on **your Windows PC** inside `%LOCALAPPDATA%\RecallDesk\recalldesk.db` and inside **your phone's** local app database.
   - No central developer server stores, reads, or mines your files or links.
2. **24-Hour Sync Without VPN (Wi-Fi + 4G/5G Anywhere):**
   - **At Home (Same Wi-Fi):** RecallMobile connects directly to your PC over local Wi-Fi (`http://<PC-IP>:8765`) at full LAN speed.
   - **Away From Home (5G / Office Wi-Fi):** RecallDesk runs a bundled **Cloudflare Quick Tunnel** (`tools\cloudflared.exe`) providing an encrypted HTTPS bridge (`https://*.trycloudflare.com`). Only an **AES-256-GCM encrypted** discovery pointer is published via `ntfy.sh`—only your paired phone holding your secret token can decrypt the tunnel URL.
   - **Requirement:** Leave RecallDesk running on PC (or close the window using **X** while signed in so the tiny background sync service stays active).
3. **Optional "Own Cloud" Integration (Your Own Google Drive / OneDrive / Dropbox):**
   - Inside RecallDesk **Settings -> Own Cloud Folder & Mobile Sync -> Choose Cloud Folder…**, you can point backups directly to **your own** Google Drive (`G:\My Drive`), OneDrive, or Dropbox folder.
   - RecallDesk saves compressed local snapshots (`RecallDesk_Backup_*.zip`) inside *your* personal cloud drive—never on anyone else's server.

---

## 2. Step-by-Step Windows Setup (`Publish\Windows\`)

1. Copy the **`Windows`** folder from `Publish` to a permanent folder on your PC (for example `C:\Apps\RecallDesk\` or `Documents\RecallDesk\`).  
   > Keep **`tools\cloudflared.exe`** inside the same folder next to `RecallDesk.exe` so 24-hour remote mobile sync works automatically.
2. *(Optional)* Double-click **`Create_Desktop_Shortcut.cmd`** to add **RecallDesk** to your Desktop and Start Menu.
3. Double-click **`RecallDesk.exe`** to launch.
   - **Windows SmartScreen Notice:** Because this friend-preview binary is independently packaged without a paid EV certificate, Windows may show *"Windows protected your PC"*. Click **More info** -> **Run anyway** (you can verify exact file hashes in `SHA256_CHECKSUMS.txt`).
4. **Create Your Personal Account (First Launch):**
   - Choose a **Login ID** (3–32 characters, lowercase letters/numbers/`.`/`_`/`-`) and **Password** (minimum 6 characters).
   - **IMPORTANT:** Write down or copy the one-time **Recovery Key (`REC-XXXX-XXXX-XXXX-XXXX`)** shown right after signup! Because there is no central server, this Recovery Key is the only way to reset a forgotten password offline without losing access to your vault.
   - Keep **Keep me signed in on this PC** checked for convenience, or uncheck it to prompt for your password every launch.
5. **Select Folders or Drives to Index:**
   - Open **Settings and theme** -> **Choose Folders, Drives, or Full Scan…** to select specific folders/drives (`Documents`, `Downloads`, Drive `D:\`, etc.) instead of scanning your entire computer unnecessarily.
6. **Get Your Mobile Pairing Link:**
   - Click **Share** / **Phone & Sync Setup…** in RecallDesk to view your **QR Code** and full **Pairing Link** (`https://...trycloudflare.com/?token=...&lan=...`).

---

## 3. Step-by-Step Android Setup (`Publish\Android\`)

1. Copy **`RecallMobile-v1.0.0.apk`** onto your Android phone (USB, WhatsApp file transfer, or Drive) and tap it to install.
   - If Android asks, allow **Install unknown apps** for your file manager/browser.
2. Open **RecallMobile**.
3. **Sign In at Launch (Two Options):**
   - **Pair & Sign In (Recommended if you set up PC first):**
     1. Paste your PC's **Pairing Link** from RecallDesk (`Phone & Sync Setup…`).
     2. Enter the **same Login ID and Password** you created on your Windows PC.
     3. Tap **Sign In & Connect PC** — verifies against your PC securely, stores an offline login verifier on your phone, and immediately starts syncing!
   - **Create Local (If installing on phone before setting up PC):**
     1. Switch to **Create Local**, choose a Login ID & Password, save your mobile Recovery Key, and pair with PC anytime later in Settings.
4. **Grant Storage & Background Sync Permissions:**
   - Tap **Allow All Files Access** banner inside RecallMobile if you want to search local phone PDFs/docs/media (or just pick specific folders under **⚙ Folders & Settings**).
   - Under **Bridge Setup**, tap **Allow Unrestricted Battery** so Android does not pause 15-minute 24h background sync.

---

## 4. Everyday Workflows

### A. Save Instagram Reels, YouTube Shorts, LinkedIn & Web Pages
- **On Phone:** In Instagram / YouTube / LinkedIn / Chrome, tap **Share** -> **RecallMobile**. RecallMobile immediately extracts the clean title, creator, caption/transcript, metadata, thumbnail preview, and auto-queues it to sync to your PC even if you are offline!
- **On PC:** Press **`Ctrl+L`** (or **`+ Add link or file`**), paste one or multiple links, and press **Save**. Click any item -> click the thumbnail / **Preview** button for full-screen media preview.
- **WhatsApp Chat Exports:** In WhatsApp -> Chat Menu -> *More -> Export Chat (Without Media)* -> import the `.txt` or `.zip` via **Import WhatsApp chat** in RecallDesk to extract and enrich every shared link cleanly.

### B. Search Everything Instantly
- On PC (`Ctrl+K`) or Phone (type or tap the **Mic** icon for voice search), type any keyword from a filename, PDF body, Instagram caption, YouTube summary, personal note, or topic tag.

### C. Lock vs. Sign Out (Privacy Control)
- **Lock App (Settings -> Account & Security -> Lock App):** Hides/locks the RecallDesk window until you re-enter your password, **keeping 24h background mobile sync running** so your phone still works while away.
- **Sign Out & Stop Sync (Settings -> Account & Security -> Sign Out & Stop Sync):** Locks the app **and shuts down the 24h background sync server** until you sign in again (recommended on shared PCs).

### D. Own Cloud Backup & Restore
- Open **Settings and theme** -> **Own Cloud Folder & Mobile Sync** -> **Choose Cloud Folder…** and select your synced **Google Drive / OneDrive / Dropbox** folder.
- Click **Back Up Now** (or leave daily auto-backup enabled) to save encrypted-safe local database + mobile notes snapshots into `<YourCloudFolder>\RecallDesk Backups`.

---

## 5. 14-Day Free Trial & Activation Key (Windows)

- RecallDesk works with **full features unlocked automatically for 14 days**—no key needed on install.
- After Day 14, RecallDesk displays your hardware **Device ID** (`RDK-XXXX-XXXX-XXXX-XXXX`).
- Copy and send that Device ID directly to the app distributor to receive your short 25-character **Product Key** (`XXXXX-XXXXX-XXXXX-XXXXX-XXXXX`).

---

## 6. How to Provide Direct Feedback

- **On Windows PC:** Click **✎ Send feedback** at the bottom-left of the sidebar -> pick Category (`Bug Report`, `Feature Idea`, `Sync / Reel Issue`, `UI / UX`), describe what happened, and click:
  - **Save Feedback ZIP** *(saves `RecallDesk_Feedback_<user>_<time>.zip` + copies sanitized text)*, or
  - **Copy Summary** / **Email Draft**.
- **On Android Phone:** Tap **⚙ Settings -> Send Feedback** -> fill summary/details -> tap **Share Feedback** to send directly via **WhatsApp, Gmail, or Telegram**.
- *Privacy note:* Feedback exports include only version, OS, library counts, and Login ID—never your documents, links, passwords, or pairing token.

---

## 7. Troubleshooting

| Issue | Quick Fix |
|---|---|
| **Mobile says "Bridge unreachable" on home Wi-Fi** | Open RecallDesk -> `Phone & Sync Setup…` -> click **Enable LAN / Firewall Port 8765** (approve Windows UAC prompt). Ensure PC and Phone aren't on an isolated Guest Wi-Fi. |
| **Remote 5G sync shows offline** | Confirm `tools\cloudflared.exe` sits inside `Publish\Windows\tools\` beside `RecallDesk.exe`, and `Remote Anywhere Sync` toggle is ON in RecallDesk Share setup. |
| **Reel/Post only shows link without caption** | Select the item -> click **`⋯` -> Re-fetch Link Details** on PC, or **`Refresh Incomplete Links`**. |
| **Forgot local password** | On the Sign-In screen, click **Forgot / Recover** and enter your saved 16-character **`REC-XXXX-XXXX-XXXX-XXXX`** Recovery Key to set a new password offline without losing files. |
| **SmartScreen warning on Windows** | Click **More info** -> **Run anyway**. Compare file hash against `SHA256_CHECKSUMS.txt`. |
