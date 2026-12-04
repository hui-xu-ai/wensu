@echo off
rem One double-click to see the wensu settings page.
rem Started from your own desktop session on purpose: a process launched by another
rem program cannot write inside the library, so its cleanup would always fail.
setlocal
cd /d "%~dp0"
set TEMP=%~dp0.tmp
set TMP=%~dp0.tmp
if not exist "%TEMP%" mkdir "%TEMP%"

set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo Cannot find %PY%
  echo Run this file from the scholar-search folder.
  pause
  exit /b 1
)

echo ==========================================================
echo   wensu settings page
echo   http://127.0.0.1:19872/     ^(a browser tab opens too^)
echo.
echo   Keep this window open while you use the page.
echo   Close this window to stop the page.
echo ==========================================================
echo.
start "" http://127.0.0.1:19872/
"%PY%" -m scholar_search.cli ui --no-open
