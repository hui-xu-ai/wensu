@echo off
rem One double-click to open the wensu settings page in YOUR session.
rem
rem Two things this script has to get right, both learned the hard way:
rem  1) Which interpreter. On this machine the repo venv
rem     (.venv\Scripts\python.exe, a uv-downloaded CPython) can only write inside the
rem     repository, so deleting papers fails there. The system Python writes normally.
rem     Measured 2026-12-05: cmd / PowerShell / node could all write the same folder.
rem  2) The port. If an old instance is already listening, the new one cannot bind and
rem     exits silently — the browser then keeps showing the old, read-only page. So ask
rem     the running instance to step aside first.
setlocal
cd /d "%~dp0"
set TEMP=%~dp0.tmp
set TMP=%~dp0.tmp

set "PORT=19872"
set "URL=http://127.0.0.1:%PORT%/"

echo ==========================================================
echo   wensu settings page
echo   %URL%
echo ==========================================================
echo.

powershell -NoProfile -Command ^
  "try { $c = Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction Stop } catch { exit 0 }; " ^
  "if ($c) { Write-Host 'port %PORT% is in use - asking that instance to exit...'; " ^
  "  try { Invoke-WebRequest -Method Post '%URL%do/step-aside' -TimeoutSec 5 | Out-Null } catch {} ; " ^
  "  Start-Sleep -Seconds 2; exit 0 }"

set "PY="
where wensu >nul 2>&1 && set "PY=wensu"
if not defined PY if exist "D:\Python\Python314\python.exe" set "PY=D:\Python\Python314\python.exe"
if not defined PY if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not defined PY (
  echo Cannot find wensu or a Python that has it installed.
  echo Install it first:  pip install wensu
  pause
  exit /b 1
)

echo interpreter: %PY%
echo Keep this window open while you use the page; close it to stop.
echo.
start "" "%URL%"
if /i "%PY%"=="wensu" (
  wensu ui --no-open --port %PORT%
) else (
  "%PY%" -m scholar_search.cli ui --no-open --port %PORT%
)
