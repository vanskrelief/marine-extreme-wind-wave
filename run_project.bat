@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
set "PROJECT_APP=%~dp0src\member_c\app.py"
set "PROJECT_PORT=8501"
set "PROJECT_URL=http://127.0.0.1:%PROJECT_PORT%"

rem Reuse only the Streamlit process serving this checkout.
powershell.exe -NoProfile -Command ^
  "$listener = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $env:PROJECT_PORT -State Listen -ErrorAction SilentlyContinue;" ^
  "if (-not $listener) { exit 1 };" ^
  "$command = (Get-CimInstance Win32_Process -Filter ('ProcessId=' + $listener.OwningProcess)).CommandLine;" ^
  "$app = [regex]::Escape($env:PROJECT_APP);" ^
  "if ($command -match (' -m streamlit run \x22?' + $app + '\x22? ')) { exit 0 }; exit 1"
if not errorlevel 1 (
  echo Project already running at %PROJECT_URL%
  if /i not "%STREAMLIT_SERVER_HEADLESS%"=="true" start "" "%PROJECT_URL%"
  exit /b 0
)

set "PROJECT_PYTHON=.venv-wind\Scripts\python.exe"
if not exist "%PROJECT_PYTHON%" set "PROJECT_PYTHON=.venv\Scripts\python.exe"
if not exist "%PROJECT_PYTHON%" (
  echo Follow README.md to create .venv and install requirements first.
  pause
  exit /b 1
)
"%PROJECT_PYTHON%" -m streamlit run "%PROJECT_APP%" --server.address 127.0.0.1 --server.port %PROJECT_PORT%
set "PROJECT_EXIT=%ERRORLEVEL%"
pause
exit /b %PROJECT_EXIT%
