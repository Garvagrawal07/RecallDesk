$ErrorActionPreference = "Stop"

$DocFinderRoot = Split-Path -Parent $PSScriptRoot
Set-Location $DocFinderRoot

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    throw "Local .venv not found in $DocFinderRoot"
}

$PublishRoot = Join-Path $DocFinderRoot "Publish"
$PublishWin = Join-Path $PublishRoot "Windows"
$PublishWinTools = Join-Path $PublishWin "tools"
$PublishAndroid = Join-Path $PublishRoot "Android"

$CloudflaredSrc = "C:\Program Files (x86)\cloudflared\cloudflared.exe"
$ApkSrc = "D:\Dev\apps\recall-mobile\app\build\outputs\apk\release\app-release.apk"

if (-not (Test-Path $CloudflaredSrc)) {
    throw "Expected cloudflared binary not found at $CloudflaredSrc"
}
if (-not (Test-Path $ApkSrc)) {
    throw "Release APK not found at $ApkSrc. Run Gradle assembleRelease first."
}

# 1. Stop any running RecallDesk GUI / bridge daemon cleanly before overwriting binaries
try {
    .\.venv\Scripts\python.exe -c "from doc_finder.app import request_daemon_handover; from doc_finder.database import DocumentDatabase; from doc_finder.paths import get_default_db_path; db = DocumentDatabase(get_default_db_path()); request_daemon_handover(db.get_or_create_share_token())" | Out-Null
} catch {}
Get-Process -Name "RecallDesk" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 700

# 2. Rebuild standalone Windows RecallDesk.exe
& (Join-Path $PSScriptRoot "build_exe.ps1")

if (-not (Test-Path "dist\RecallDesk.exe")) {
    throw "Build failed: dist\RecallDesk.exe missing."
}

# 3. Assemble clean Publish folder (zero private keys or signing secrets!)
if (Test-Path $PublishRoot) {
    Remove-Item $PublishRoot -Recurse -Force
}
New-Item -ItemType Directory -Path $PublishWinTools -Force | Out-Null
New-Item -ItemType Directory -Path $PublishAndroid -Force | Out-Null

Copy-Item "dist\RecallDesk.exe" (Join-Path $PublishWin "RecallDesk.exe")
Copy-Item $CloudflaredSrc (Join-Path $PublishWinTools "cloudflared.exe")
Copy-Item (Join-Path $PSScriptRoot "templates\Create_Desktop_Shortcut.cmd") (Join-Path $PublishWin "Create_Desktop_Shortcut.cmd")

Copy-Item $ApkSrc (Join-Path $PublishAndroid "RecallMobile-v1.0.0.apk")

Copy-Item (Join-Path $PSScriptRoot "templates\USER_AND_WORKING_GUIDE.md") (Join-Path $PublishRoot "USER_AND_WORKING_GUIDE.md")
.\.venv\Scripts\python.exe (Join-Path $PSScriptRoot "generate_guide.py") --output (Join-Path $PublishRoot "USER_AND_WORKING_GUIDE.pdf")

$StartHere = @"
RecallDesk v1.0.0 + RecallMobile APK — Friends Quick Start
===========================================================

1. WINDOWS PC:
   - Copy the "Windows\" folder to your PC (for example C:\Apps\RecallDesk\).
     Keep "tools\cloudflared.exe" beside "RecallDesk.exe" for 24h mobile sync.
   - Double-click "RecallDesk.exe" (SmartScreen: click "More info" -> "Run anyway").
   - Create your Login ID & Password and SAVE YOUR RECOVERY KEY (REC-XXXX-...).

2. ANDROID PHONE:
   - Copy "Android\RecallMobile-v1.0.0.apk" to your phone and install it.
   - Choose "Pair & Sign In", paste your PC Pairing Link from RecallDesk ("Share"),
     and sign in with the SAME Login ID & Password.

3. PRIVACY & CLOUD:
   - Zero central server: your data stays on your own devices (or inside your own
     Google Drive / OneDrive folder if you choose one in Settings).

4. FEEDBACK & FULL GUIDE:
   - Open "USER_AND_WORKING_GUIDE.pdf" for full instructions, troubleshooting,
     and how to send direct feedback from Desktop or Mobile.
"@
$StartHere | Set-Content -Path (Join-Path $PublishRoot "00_START_HERE.txt") -Encoding UTF8

# 4. Generate SHA-256 verification file
$FilesToHash = @(
    "Windows\RecallDesk.exe",
    "Windows\tools\cloudflared.exe",
    "Windows\Create_Desktop_Shortcut.cmd",
    "Android\RecallMobile-v1.0.0.apk",
    "USER_AND_WORKING_GUIDE.pdf",
    "USER_AND_WORKING_GUIDE.md"
)
$HashLines = foreach ($Rel in $FilesToHash) {
    $Full = Join-Path $PublishRoot $Rel
    $H = (Get-FileHash -Path $Full -Algorithm SHA256).Hash.ToLowerInvariant()
    "$H  $Rel"
}
$HashLines | Set-Content -Path (Join-Path $PublishRoot "SHA256_CHECKSUMS.txt") -Encoding UTF8

# 5. Create single-archive friend release ZIP inside Publish\
$ReleaseZip = Join-Path $PublishRoot "RecallDesk-Friends-Release-v1.0.0.zip"
$ItemsToZip = Get-ChildItem -Path $PublishRoot | Where-Object { $_.Name -ne "RecallDesk-Friends-Release-v1.0.0.zip" } | Select-Object -ExpandProperty FullName
Compress-Archive -Path $ItemsToZip -DestinationPath $ReleaseZip -Force

Write-Output "Publish bundle generated cleanly at: $PublishRoot"
Get-ChildItem -Path $PublishRoot -Recurse -File | ForEach-Object {
    $Rel = $_.FullName.Substring($PublishRoot.Length + 1)
    "{0,-48} {1,10:N0} bytes" -f $Rel, $_.Length
}
