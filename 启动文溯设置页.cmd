@echo off
rem Double-click this file to start the wensu settings page.
rem It must be started from your own desktop session: a process launched by another
rem program (an agent, a service) cannot delete files in the library, so cleanup there
rem fails no matter what the page does.
setlocal
cd /d "%~dp0"
set TEMP=%~dp0.tmp
set TMP=%~dp0.tmp
if not exist "%TEMP%" mkdir "%TEMP%"
echo Starting wensu ui ... a browser tab opens at http://127.0.0.1:19872/
echo Keep this window open while you use the page; close it (or press Ctrl+C) to stop.
echo.
".venv\Scripts\python.exe" -m scholar_search.cli ui
echo.
echo wensu ui stopped. Press any key to close this window.
pause >nul
