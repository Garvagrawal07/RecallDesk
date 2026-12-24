Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = "D:\Dev\apps\doc-finder"
WshShell.Run """D:\Dev\apps\doc-finder\.venv\Scripts\pythonw.exe"" -m doc_finder.app", 0, False
