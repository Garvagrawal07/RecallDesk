@echo off
setlocal
set "HERE=%~dp0"
set "EXE=%HERE%RecallDesk.exe"
if not exist "%EXE%" (
    echo RecallDesk.exe was not found next to this script: "%EXE%"
    pause
    exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$ws = New-Object -ComObject WScript.Shell;" ^
    "$desk = Join-Path ([Environment]::GetFolderPath('Desktop')) 'RecallDesk.lnk';" ^
    "$s1 = $ws.CreateShortcut($desk); $s1.TargetPath = '%EXE%'; $s1.WorkingDirectory = '%HERE%'; $s1.IconLocation = '%EXE%,0'; $s1.Description = 'RecallDesk Knowledge & Reels Workspace'; $s1.Save();" ^
    "$start = Join-Path ([Environment]::GetFolderPath('Programs')) 'RecallDesk.lnk';" ^
    "$s2 = $ws.CreateShortcut($start); $s2.TargetPath = '%EXE%'; $s2.WorkingDirectory = '%HERE%'; $s2.IconLocation = '%EXE%,0'; $s2.Description = 'RecallDesk Knowledge & Reels Workspace'; $s2.Save();" ^
    "Write-Host 'Created Desktop and Start Menu shortcuts for RecallDesk.'"
pause
