@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" "scripts\issue_tester_key.py" %*
pause
