$ErrorActionPreference = "Stop"

Set-Location (Split-Path -Parent $PSScriptRoot)

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    throw "Local .venv not found. Create it with: python -m venv .venv"
}

$AppVersion = "1.0.0"
$ReleaseName = "RecallDesk-v$AppVersion-win64"
$ReleaseDir = Join-Path "dist" $ReleaseName
$ReleaseZip = Join-Path "dist" "$ReleaseName.zip"

.\.venv\Scripts\pip.exe install -e ".[packaging]" -q

# Build optimized standalone Release executable (strips assert checks & test subpackages)
.\.venv\Scripts\python.exe -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --optimize 1 `
    --name RecallDesk `
    --icon assets\recalldesk_v2.ico `
    --version-file packaging\version_info.txt `
    --add-data "assets;assets" `
    --paths src `
    --collect-all customtkinter `
    --collect-all pypdfium2 `
    --collect-all qrcode `
    --collect-all cryptography `
    --exclude-module pytest `
    --exclude-module _pytest `
    --exclude-module qrcode.tests `
    --exclude-module tkinter.test `
    --exclude-module unittest `
    --exclude-module private_keys `
    src\doc_finder\app.py

if (-not (Test-Path "dist\RecallDesk.exe")) {
    throw "Build finished without producing dist\RecallDesk.exe"
}

# Assemble sharable release bundle folder + ZIP + SHA-256 checksum
if (Test-Path $ReleaseDir) { Remove-Item $ReleaseDir -Recurse -Force }
if (Test-Path $ReleaseZip) { Remove-Item $ReleaseZip -Force }

New-Item -ItemType Directory -Path $ReleaseDir | Out-Null
Copy-Item "dist\RecallDesk.exe" (Join-Path $ReleaseDir "RecallDesk.exe")
Copy-Item "packaging\README_TESTERS.txt" (Join-Path $ReleaseDir "README_TESTERS.txt")
if (Test-Path "PRIVACY.md") { Copy-Item "PRIVACY.md" (Join-Path $ReleaseDir "PRIVACY.md") }
if (Test-Path "LICENSE") { Copy-Item "LICENSE" (Join-Path $ReleaseDir "LICENSE") }

$HashObj = Get-FileHash -Path (Join-Path $ReleaseDir "RecallDesk.exe") -Algorithm SHA256
"$($HashObj.Hash.ToLowerInvariant())  RecallDesk.exe" | Set-Content -Path (Join-Path $ReleaseDir "SHA256.txt") -Encoding UTF8

Compress-Archive -Path "$ReleaseDir\*" -DestinationPath $ReleaseZip -Force

Write-Output "Built release executable: dist\RecallDesk.exe"
Write-Output "Built tester bundle:      $ReleaseDir"
Write-Output "Built tester archive:     $ReleaseZip"
Write-Output "SHA-256 (RecallDesk.exe): $($HashObj.Hash.ToLowerInvariant())"
