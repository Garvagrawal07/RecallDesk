@echo off
cd /d "%~dp0"
echo Starting RecallDesk Live UI/UX Side-by-Side Dev Mode...
".venv\Scripts\python.exe" -m doc_finder.live_reload
pause
