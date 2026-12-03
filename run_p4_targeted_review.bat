@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PROJECT_PYTHON=.venv\Scripts\python.exe"
if not exist "%PROJECT_PYTHON%" set "PROJECT_PYTHON=.venv-wind\Scripts\python.exe"
if not exist "%PROJECT_PYTHON%" (
    echo Follow README.md to create .venv and install requirements first.
    exit /b 1
)
"%PROJECT_PYTHON%" -X utf8 -m scripts.open_p4_02_targeted_review
set "PROJECT_EXIT=%ERRORLEVEL%"
if not "%PROJECT_EXIT%"=="0" pause
exit /b %PROJECT_EXIT%
