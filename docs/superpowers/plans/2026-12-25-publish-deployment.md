# RecallDesk & RecallMobile Publish Release Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement self-signup Login ID & Password authentication, own-cloud folder controls, and direct Feedback capture across RecallDesk (Windows) and RecallMobile (Android), then package a complete friend-distributable release in `D:\Dev\apps\doc-finder\Publish\`.

**Architecture:** Option 1 Local-First + User's Own Cloud Folder Hybrid with zero central user-data server. Windows stores salted PBKDF2-HMAC credentials and a one-time offline recovery key locally in SQLite (`users` table), protects `POST /api/bridge/login` behind the 96-bit `X-RecallDesk-Token` pairing secret plus rate limiting, and pairs with Android so friends can either pair & sign in with their PC credentials or create a local mobile account first. Both apps export sanitized direct-feedback bundles/shares without hardcoded developer contact URLs.

**Tech Stack:** Python 3.12+ (`customtkinter`, `sqlite3`, `hashlib`, `hmac`, `zipfile`, `PyInstaller`), Microsoft Edge headless HTML-to-PDF (`USER_AND_WORKING_GUIDE.pdf`), Kotlin / Jetpack Compose (`RecallMobile`, `SecretKeyFactory` PBKDF2WithHmacSHA256, Gradle 9.8.2 + release keystore).

**Spec:** `D:\Dev\apps\doc-finder\docs\superpowers\specs\2026-12-25-publish-deployment-design.md`

## Global Constraints

- Option 1 Privacy-First Local + User's Own Cloud Hybrid: zero central cloud database, file storage, or developer feedback server.
- Never bundle `private_keys/`, signing scripts, keystores, or personal secrets inside `D:\Dev\apps\doc-finder\Publish\` or git (`private_keys/`, `Publish/`, `*.exe`, `*.apk`, `*.jks`, `*.keystore` stay gitignored).
- Login IDs normalize lowercase (`^[a-z0-9_.-]{3,32}$`); passwords require minimum 6 characters; hashed with PBKDF2-HMAC-SHA256 (200,000 iterationsdesktop/100,000 mobile, 16-byte random salt, `hmac.compare_digest` / constant-time check).
- `POST /api/bridge/login` ALWAYS requires valid `X-RecallDesk-Token` (pairing secret) + `login_id` + `password`, and rate-limits failures to 5 per 60 seconds per client IP (`HTTP 429`).
- Retain the 14-day automatic free trial and 25-char Microsoft-style activation keys (`licensing.py`) for desktop releases.
- Target output directory: `D:\Dev\apps\doc-finder\Publish\` containing `00_START_HERE.txt`, `USER_AND_WORKING_GUIDE.pdf`, `USER_AND_WORKING_GUIDE.md`, `SHA256_CHECKSUMS.txt`, `Windows\RecallDesk.exe`, `Windows\tools\cloudflared.exe`, `Windows\Create_Desktop_Shortcut.cmd`, `Android\RecallMobile-v1.0.0.apk`, and `RecallDesk-Friends-Release-v1.0.0.zip`.

## Review Focus

1. Empty/whitespace/uppercase or malformed `login_id` (e.g., `"  Alice_01  "` vs `"a"` or `"user/bad"`) and passwords `< 6` chars or mismatched confirmation -> normalized cleanly or rejected with clear validation error (`Task 1` & `Task 5`).
2. Brute-force password attempts on `/api/bridge/login` with valid pairing token vs. requests missing `X-RecallDesk-Token` -> `403` when pairing token invalid, `429` after 5 failed credential attempts within 60s (`Task 2`).
3. Desktop "Lock App" vs "Sign Out & Stop Sync": Lock keeps `--bridge-daemon` allowed; Sign Out sets `bridge_stopped_by_user=1` so `--bridge-daemon` is skipped/stopped on close (`Task 4`).
4. Feedback diagnostic sanitizer: must strip any secrets (`share_token`, password hashes, recovery hashes, raw document text) before writing ZIP or Share text (`Task 3` & `Task 6`).
5. Existing pre-account database upgrade: when `RecallDesk` opens a DB with existing documents/links (`users` table empty), creating the first Login ID preserves 100% of existing items (`Task 1` & `Task 4`).

---

### Task 1: Desktop Local Account Auth & Recovery (`auth.py` + `database.py`)

**Files:**
- Create: `D:\Dev\apps\doc-finder\src\doc_finder\auth.py`
- Modify: `D:\Dev\apps\doc-finder\src\doc_finder\database.py` (schema `users` table + auth settings helpers)
- Test: `D:\Dev\apps\doc-finder\tests\test_doc_finder.py`

**Interfaces:**
- Consumes: `DocumentDatabase._connect()`, `get_setting()`, `set_setting()`.
- Produces:
  - `normalize_login_id(raw: str) -> str`
  - `create_local_account(db: DocumentDatabase, login_id: str, password: str, *, keep_signed_in: bool = True) -> AccountCreateResult` (`login_id`, `recovery_key`, `credential_version`)
  - `authenticate_local_account(db: DocumentDatabase, login_id: str, password: str) -> AccountAuthResult` (`ok`, `reason`, `login_id`, `salt_b64`, `verifier_b64`, `credential_version`)
  - `change_local_password(db: DocumentDatabase, login_id: str, current_password: str, new_password: str) -> int`
  - `reset_password_with_recovery_key(db: DocumentDatabase, login_id: str, recovery_key: str, new_password: str) -> AccountCreateResult`
  - `get_active_account(db: DocumentDatabase) -> LocalAccountInfo | None`
  - `should_prompt_login_on_launch(db: DocumentDatabase) -> tuple[bool, bool]` (`needs_signup`, `needs_signin`)

- [ ] **Step 1: Write failing tests for desktop account creation, auth, recovery key reset, and normalization**

```python
def test_local_account_signup_auth_and_recovery(tmp_path: Path):
    from doc_finder.auth import (
        authenticate_local_account,
        change_local_password,
        create_local_account,
        normalize_login_id,
        reset_password_with_recovery_key,
    )
    from doc_finder.database import DocumentDatabase

    db = DocumentDatabase(tmp_path / "auth.db")
    assert normalize_login_id("  Garv.Desk_01 ") == "garv.desk_01"

    with pytest.raises(ValueError):
        normalize_login_id("ab")
    with pytest.raises(ValueError):
        create_local_account(db, "garv_desk", "12345")  # < 6 chars

    created = create_local_account(db, "Garv_Desk", "pass1234")
    assert created.login_id == "garv_desk"
    assert created.recovery_key.startswith("REC-")
    assert len(created.recovery_key) == 23

    ok_res = authenticate_local_account(db, "GARV_DESK", "pass1234")
    assert ok_res.ok and ok_res.login_id == "garv_desk" and ok_res.credential_version == 1

    bad_res = authenticate_local_account(db, "garv_desk", "wrongpass")
    assert not bad_res.ok

    new_ver = change_local_password(db, "garv_desk", "pass1234", "newpass56")
    assert new_ver == 2
    assert not authenticate_local_account(db, "garv_desk", "pass1234").ok

    reset = reset_password_with_recovery_key(db, "garv_desk", created.recovery_key, "recovered78")
    assert reset.credential_version == 3
    assert reset.recovery_key != created.recovery_key
    assert authenticate_local_account(db, "garv_desk", "recovered78").ok
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_doc_finder.py::test_local_account_signup_auth_and_recovery -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'doc_finder.auth'`)

- [ ] **Step 3: Add `users` table to `DocumentDatabase._init_schema` and implement `src\doc_finder\auth.py`**

Implement PBKDF2-HMAC-SHA256 (`200_000` rounds, 16-byte salt), base32 unambiguous recovery key formatting (`REC-XXXX-XXXX-XXXX-XXXX`), single-owner update/migration without clearing existing `documents`/`saved_links`, and `hmac.compare_digest`.

- [ ] **Step 4: Run test to verify it passes**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_doc_finder.py::test_local_account_signup_auth_and_recovery -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/doc_finder/auth.py src/doc_finder/database.py tests/test_doc_finder.py
git commit -m "feat(auth): add local Login ID + PBKDF2 password & recovery key auth"
```

---

### Task 2: Hardened Bridge Login & Owner Status (`share_server.py`)

**Files:**
- Modify: `D:\Dev\apps\doc-finder\src\doc_finder\share_server.py`
- Test: `D:\Dev\apps\doc-finder\tests\test_doc_finder.py`

**Interfaces:**
- Consumes: `auth.authenticate_local_account`, `auth.get_active_account`
- Produces:
  - `POST /api/bridge/login` (JSON `{token?, login_id, password}` + `X-RecallDesk-Token` header; returns `{ok, login_id, salt_b64, verifier_b64, credential_version, pc_name}` or `401`/`403`/`429`)
  - Updated `GET /api/bridge/status` adding `"owner_login_id"` and `"credential_version"`

- [ ] **Step 1: Write failing test for `/api/bridge/login` token gating, credential check, and 5-failure rate limit**

```python
def test_bridge_login_requires_token_and_rate_limits(tmp_path: Path):
    import urllib.error
    import urllib.request
    from doc_finder.auth import create_local_account
    from doc_finder.database import DocumentDatabase
    from doc_finder.share_server import ShareServer

    db = DocumentDatabase(tmp_path / "bridge_auth.db")
    create_local_account(db, "friend01", "secret99")
    token = db.get_or_create_share_token()
    srv = ShareServer(db, port=0, auth_token=token)
    assert srv.start()
    try:
        base = f"http://127.0.0.1:{srv.port}"
        # Missing pairing token -> 403
        req = urllib.request.Request(
            f"{base}/api/bridge/login",
            data=json.dumps({"login_id": "friend01", "password": "secret99"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req)
        assert exc_info.value.code == 403

        # 5 wrong passwords -> 401, 6th -> 429
        for attempt in range(6):
            r = urllib.request.Request(
                f"{base}/api/bridge/login",
                data=json.dumps({"login_id": "friend01", "password": "wrong"}).encode(),
                headers={"Content-Type": "application/json", "X-RecallDesk-Token": token},
            )
            with pytest.raises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(r)
            assert err.value.code == (429 if attempt == 5 else 401)
    finally:
        srv.stop()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_doc_finder.py::test_bridge_login_requires_token_and_rate_limits -v`
Expected: FAIL (HTTP 404 or unhandled POST path)

- [ ] **Step 3: Implement `POST /api/bridge/login` + per-IP sliding-window rate limiter & `/api/bridge/status` metadata in `share_server.py`**

- [ ] **Step 4: Run test to verify it passes**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_doc_finder.py::test_bridge_login_requires_token_and_rate_limits -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/doc_finder/share_server.py tests/test_doc_finder.py
git commit -m "feat(bridge): add token-gated & rate-limited /api/bridge/login endpoint"
```

---

### Task 3: Sanitized Desktop Feedback Bundle (`feedback.py`)

**Files:**
- Create: `D:\Dev\apps\doc-finder\src\doc_finder\feedback.py`
- Test: `D:\Dev\apps\doc-finder\tests\test_doc_finder.py`

**Interfaces:**
- Consumes: `DocumentDatabase`, `get_user_data_dir()`, `auth.get_active_account()`, `licensing.load_and_verify_installed_license()`
- Produces:
  - `build_feedback_text(db, category: str, summary: str, details: str, *, include_diagnostics: bool = True) -> str`
  - `create_feedback_archive(db, category: str, summary: str, details: str, *, include_diagnostics: bool = True, out_dir: Path | None = None) -> FeedbackArchiveResult`

- [ ] **Step 1: Write failing test ensuring feedback ZIP contains sanitized diagnostics and excludes tokens/passwords/file contents**

```python
def test_feedback_archive_excludes_secrets(tmp_path: Path):
    from doc_finder.auth import create_local_account
    from doc_finder.database import DocumentDatabase
    from doc_finder.feedback import create_feedback_archive

    db = DocumentDatabase(tmp_path / "fb.db")
    create_local_account(db, "alice", "mysecretpass")
    tok = db.get_or_create_share_token()
    res = create_feedback_archive(
        db,
        category="Sync / Reel Issue",
        summary="Tunnel check",
        details="Works on Wi-Fi",
        include_diagnostics=True,
        out_dir=tmp_path / "feedback",
    )
    assert res.archive_path.is_file()
    with zipfile.ZipFile(res.archive_path, "r") as zf:
        raw = "\n".join(zf.read(n).decode("utf-8", errors="ignore") for n in zf.namelist())
    assert "alice" in raw
    assert "Tunnel check" in raw
    assert tok not in raw
    assert "mysecretpass" not in raw
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_doc_finder.py::test_feedback_archive_excludes_secrets -v`
Expected: FAIL (`ModuleNotFoundError`)

- [ ] **Step 3: Implement `src\doc_finder\feedback.py`**

- [ ] **Step 4: Run test to verify it passes**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_doc_finder.py::test_feedback_archive_excludes_secrets -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/doc_finder/feedback.py tests/test_doc_finder.py
git commit -m "feat(feedback): add sanitized desktop feedback bundle & summary builder"
```

---

### Task 4: Desktop UI Integration (`ui.py` & `app.py`)

**Files:**
- Modify: `D:\Dev\apps\doc-finder\src\doc_finder\ui.py`
- Modify: `D:\Dev\apps\doc-finder\src\doc_finder\app.py`
- Test: `D:\Dev\apps\doc-finder\tests\test_doc_finder.py`

**Interfaces:**
- Consumes: `auth`, `feedback`, `cloud_backup.resolve_cloud_backup_dir`
- Produces:
  - `AccountGateWindow` modal (Create Account w/ Recovery Key display, Sign In, Recover Password)
  - `FeedbackDialog` modal (Category, Summary, Details, Include Diagnostics, Copy Summary / Open Feedback Folder / Open Email Draft)
  - `SettingsDialog` additions: Account card (`Login ID`, `Change Password`, `Recovery Key`, `Lock App`, `Sign Out & Stop Sync`) + explicit **Own Cloud Folder & Backups** section (`Choose Cloud Folder...`, `Back Up Now`, `Restore...`, `Enable Automatic Backups`) + Sidebar **Send Feedback** trigger
  - `app.py` startup login check before `RecallDeskApp` + `_on_close` respecting `bridge_stopped_by_user`

- [ ] **Step 1: Add UI gate + feedback + sign-out daemon flag tests**

Test headless/settings state transitions (`sign_out_stops_bridge_setting`, `lock_preserves_bridge_setting`, `auth_startup_prompt_helper`) without instantiating blocking Tk mainloops.

- [ ] **Step 2: Run test to verify it fails**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_doc_finder.py -k "bridge_setting" -v`
Expected: FAIL

- [ ] **Step 3: Implement `AccountGateWindow`, `FeedbackDialog`, Settings Account & Own-Cloud polish, Sidebar Send Feedback button in `ui.py`, and login gate + lock-vs-signout wiring in `app.py`**

- [ ] **Step 4: Run full desktop pytest suite**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_doc_finder.py -v`
Expected: All existing 23 + new tests PASS (`0 failed`)

- [ ] **Step 5: Commit**

```bash
git add src/doc_finder/ui.py src/doc_finder/app.py tests/test_doc_finder.py
git commit -m "feat(ui): add Login ID gate, feedback dialog, and own-cloud controls"
```

---

### Task 5: Mobile AuthManager & Cross-Device Bridge Login (`RecallMobile`)

**Files:**
- Create: `D:\Dev\apps\recall-mobile\app\src\main\java\com\recalldesk\mobile\core\AuthManager.kt`
- Modify: `D:\Dev\apps\recall-mobile\app\src\main\java\com\recalldesk\mobile\core\BridgeClient.kt`
- Modify: `D:\Dev\apps\recall-mobile\app\src\main\java\com\recalldesk\mobile\RecallMobileApp.kt`
- Test: `D:\Dev\apps\recall-mobile\app\src\test\java\com\recalldesk\mobile\core\AuthManagerTest.kt`

**Interfaces:**
- Produces:
  - `AuthManager`: `normalizeLoginId`, `pbkdf2Hash`, `createLocalAccount`, `verifyLocalCredentials`, `saveSyncedPcVerifier`, `resetWithRecoveryKey`, `changePassword`, `setSignedInSession`
  - `BridgeClient.loginWithPc(config: BridgeConfig, loginId: String, password: String): PcLoginResult`
  - `BridgeStatusResponse` fields `ownerLoginId`, `credentialVersion`

- [ ] **Step 1: Write failing unit tests in `AuthManagerTest.kt`**

Test `normalizeLoginId`, PBKDF2 hashing/verification (matching Python's PBKDF2-HMAC-SHA256 output for cross-device compatibility or salt/hash storage), recovery key reset, and mismatched login ID rejection.

- [ ] **Step 2: Run Gradle unit test to verify failure**

Run: `D:\Dev\caches\gradle\wrapper\dists\gradle-9.8.2-all\5xecsnx1v1ypz0za8yyzm2yym\gradle-9.8.2\bin\gradle.bat -p D:\Dev\apps\recall-mobile testDebugUnitTest --no-daemon`
Expected: FAIL (`Unresolved reference: AuthManager`)

- [ ] **Step 3: Implement `AuthManager.kt`, `BridgeClient.loginWithPc`, and `RecallMobileApp` auth session state**

Use 200,000 PBKDF2WithHmacSHA256 iterations when verifying a synced PC verifier (storing `iterations` cleanly in preferences so mobile & PC hashes stay 100% compatible!).

- [ ] **Step 4: Run Gradle unit tests to verify pass**

Run: `D:\Dev\caches\gradle\wrapper\dists\gradle-9.8.2-all\5xecsnx1v1ypz0za8yyzm2yym\gradle-9.8.2\bin\gradle.bat -p D:\Dev\apps\recall-mobile testDebugUnitTest --no-daemon`
Expected: BUILD SUCCESSFUL

- [ ] **Step 5: Commit (in `recall-mobile` repo)**

```bash
git add app/src/main/java/com/recalldesk/mobile/core/AuthManager.kt app/src/main/java/com/recalldesk/mobile/core/BridgeClient.kt app/src/main/java/com/recalldesk/mobile/RecallMobileApp.kt app/src/test/java/com/recalldesk/mobile/core/AuthManagerTest.kt
git commit -m "feat(auth): add AuthManager and PC bridge credential login"
```

---

### Task 6: Mobile Login Gate UI, Direct Feedback Share Sheet & Release Keystore (`RecallMobile`)

**Files:**
- Modify: `D:\Dev\apps\recall-mobile\app\src\main\java\com\recalldesk\mobile\MainActivity.kt`
- Modify: `D:\Dev\apps\recall-mobile\app\build.gradle.kts` & `D:\Dev\apps\recall-mobile\.gitignore`
- Generate outside git/Publish: `D:\Dev\apps\recall-mobile\private_keys\recallmobile-release.jks` + `keystore.properties` (gitignored)

**Interfaces:**
- Consumes: `AuthManager`, `BridgeClient.loginWithPc`, `FileProvider`
- Produces:
  - `MobileAuthGateScreen` (2 tabs: `Pair & Sign In` and `Create Local`, Recovery Key view/reset, `[x] Remember me`)
  - Account section inside Settings + `FeedbackDialog` launching `Intent.ACTION_SEND` via Android Share Sheet (optional sanitized `.txt` diagnostics via `FileProvider`)
  - Signed release APK (`assembleRelease`)

- [ ] **Step 1: Add UI state & feedback formatter unit tests in `AuthManagerTest.kt`**

Verify `buildMobileFeedbackReport(...)` strips tokens and passwords.

- [ ] **Step 2: Implement `MobileAuthGateScreen`, `FeedbackDialog` + Share Sheet launcher, and Account Settings controls in `MainActivity.kt`**

- [ ] **Step 3: Create persistent release keystore under `D:\Dev\apps\recall-mobile\private_keys\recallmobile-release.jks` (gitignored) and wire `signingConfigs.release` in `app/build.gradle.kts`**

Ensure `.gitignore` ignores `private_keys/`, `*.jks`, `*.keystore`, `keystore.properties`.

- [ ] **Step 4: Build & test Release APK**

Run: `D:\Dev\caches\gradle\wrapper\dists\gradle-9.8.2-all\5xecsnx1v1ypz0za8yyzm2yym\gradle-9.8.2\bin\gradle.bat -p D:\Dev\apps\recall-mobile testDebugUnitTest assembleRelease --no-daemon`
Expected: `BUILD SUCCESSFUL` and `app\build\outputs\apk\release\app-release.apk` exists.

- [ ] **Step 5: Commit (in `recall-mobile` repo)**

```bash
git add app/src/main/java/com/recalldesk/mobile/MainActivity.kt app/build.gradle.kts .gitignore app/src/test/java/com/recalldesk/mobile/core/AuthManagerTest.kt
git commit -m "feat(ui,release): add mobile login gate, feedback share sheet, and release signing"
```

---

### Task 7: User & Working Guide + `Publish\` Deployment Packager (`doc-finder`)

**Files:**
- Create: `D:\Dev\apps\doc-finder\packaging\generate_guide.py`
- Create: `D:\Dev\apps\doc-finder\packaging\build_publish.ps1`
- Create: `D:\Dev\apps\doc-finder\packaging\templates\USER_AND_WORKING_GUIDE.md`
- Create: `D:\Dev\apps\doc-finder\packaging\templates\Create_Desktop_Shortcut.cmd`
- Modify: `D:\Dev\apps\doc-finder\.gitignore` (ignore `Publish/`)

**Interfaces:**
- Consumes: `dist\RecallDesk.exe`, `C:\Program Files (x86)\cloudflared\cloudflared.exe`, `D:\Dev\apps\recall-mobile\app\build\outputs\apk\release\app-release.apk`, `msedge.exe`
- Produces: Complete `D:\Dev\apps\doc-finder\Publish\` directory matching Section 4 of the Spec.

- [ ] **Step 1: Update `.gitignore` to exclude `Publish/`, `*.apk`, `*.jks`, `*.keystore`**

- [ ] **Step 2: Author comprehensive `USER_AND_WORKING_GUIDE.md` + `generate_guide.py` (HTML -> Edge headless `--print-to-pdf` -> `USER_AND_WORKING_GUIDE.pdf`)**

Guide sections:
1. Welcome & What RecallDesk + RecallMobile Do
2. Architecture & Privacy Explained (Why no central cloud is needed, how PC-to-Phone 24h sync works, and how your own Google Drive / OneDrive / Dropbox folder fits in)
3. Step-by-Step Windows Installation (including Windows SmartScreen "More info -> Run anyway") & Account Setup (Login ID, Password, Recovery Key)
4. Step-by-Step Android APK Installation ("Install unknown apps"), Pairing, & Mobile Sign-In
5. Daily Workflows: Indexing Folders/Drives, Importing WhatsApp Chats, Sharing Instagram Reels / YouTube Shorts / LinkedIn directly, Offline Queue & 24h Auto-Sync
6. Trial (14 Days Free) & 25-Char Activation Key After Day 14
7. How to Send Direct Feedback (Desktop `.zip` + Mobile Share Sheet)
8. Troubleshooting (Firewall port 8765, Battery optimization on Android, Quick Tunnel reconnect, Password recovery)

- [ ] **Step 3: Write `packaging\build_publish.ps1`**

Stops running `RecallDesk` daemon cleanly -> rebuilds `RecallDesk.exe` via `build_exe.ps1` -> runs `generate_guide.py` -> copies `RecallDesk.exe`, `cloudflared.exe` -> `Publish\Windows\tools\cloudflared.exe`, release APK -> `Publish\Android\RecallMobile-v1.0.0.apk`, writes `00_START_HERE.txt`, `SHA256_CHECKSUMS.txt`, `USER_AND_WORKING_GUIDE.md/.pdf`, and `Publish\RecallDesk-Friends-Release-v1.0.0.zip`.

- [ ] **Step 4: Commit packaging scripts & guide sources**

```bash
git add .gitignore packaging/generate_guide.py packaging/build_publish.ps1 packaging/templates/
git commit -m "build(publish): add user working guide PDF generator and Publish packager"
```

---

### Task 8: Full Build, Verification, Live Tests & GitHub Push

**Files:**
- Output: `D:\Dev\apps\doc-finder\Publish\*`

- [ ] **Step 1: Run `packaging\build_publish.ps1` to generate full `Publish\` bundle**

- [ ] **Step 2: Smoke test `Publish\Windows\RecallDesk.exe --search minto` (`exit 0`) and inspect `Publish\USER_AND_WORKING_GUIDE.pdf` visually via `read_file` (`DocumentOptions` pages 1–8)**

- [ ] **Step 3: Verify `RecallMobile-v1.0.0.apk` signature & smoke install on connected Android (`SM-S721B` via `adb install`) OR verify release signing via `apksigner verify` / `keytool`, and verify `SHA256_CHECKSUMS.txt` hashes match every file in `Publish\`**

- [ ] **Step 4: Restart detached `--bridge-daemon` (`RecallDesk.exe --bridge-daemon`) and confirm `http://127.0.0.1:8765/api/bridge/status` returns `ok: true` with `owner_login_id` field**

- [ ] **Step 5: Push both private repos (`RecallDesk` and `RecallMobile`) to `origin/main` cleanly and verify `git status` shows zero untracked leaks (no `private_keys/`, no `Publish/` binaries in git)**

---

## Self-Review Check
- Spec sections covered: 3.A (`Task 1`, `Task 4`), 3.B (`Task 2`, `Task 5`), 3.C (`Task 5`, `Task 6`), 3.D (`Task 4`), 3.E (`Task 3`, `Task 4`, `Task 6`), Section 4 (`Task 7`, `Task 8`), Section 5 (`Task 4`, `Task 6`, `Task 8`).
- Every signature in Task 1–7 matches across caller/callee (`auth.create_local_account`, `POST /api/bridge/login`, `BridgeClient.loginWithPc`, `create_feedback_archive`, `USER_AND_WORKING_GUIDE.pdf`).
- Review Focus failure modes (input normalization, rate limiting, lock vs sign-out daemon gating, secret stripping, pre-account DB upgrade) each have explicit tests pinned in Tasks 1–6.
