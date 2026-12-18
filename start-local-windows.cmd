@echo off
setlocal EnableDelayedExpansion
REM ---------------------------------------------------------------------------
REM  Quant Desk - run WITHOUT Docker (Python only, SQLite instead of Postgres).
REM  For the full stack (Postgres + nginx) use start-windows.cmd with Docker.
REM ---------------------------------------------------------------------------
cd /d "%~dp0"
title Quant Desk (no Docker)
set LOG=%~dp0run-local-log.txt
echo [%date% %time%] Quant Desk local launcher > "%LOG%"

REM --- find a Python 3.11+ (Anaconda / Miniconda / python.org / py launcher) ---
set PY=
for %%P in ("%USERPROFILE%\anaconda3\python.exe" "%USERPROFILE%\miniconda3\python.exe" "%ProgramData%\anaconda3\python.exe" "%ProgramData%\miniconda3\python.exe" "%LOCALAPPDATA%\anaconda3\python.exe" "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" "%LOCALAPPDATA%\Programs\Python\Python311\python.exe") do (
  if not defined PY if exist %%P (
    %%P -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1 && set "PY=%%~P"
  )
)
if not defined PY (
  for /f "delims=" %%P in ('where python 2^>nul') do (
    if not defined PY (
      echo %%P | find /i "WindowsApps" >nul || (
        "%%P" -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1 && set "PY=%%P"
      )
    )
  )
)
if not defined PY (
  py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1 && for /f "delims=" %%P in ('py -3 -c "import sys; print(sys.executable)"') do set "PY=%%P"
)
if not defined PY (
  echo NO_PYTHON_311 >> "%LOG%"
  echo Python 3.11 or newer was not found. Install it from https://www.python.org/downloads/ and run this again.
  pause
  exit /b 1
)
echo PYTHON=!PY! >> "%LOG%"
"!PY!" --version >> "%LOG%" 2>&1

REM --- one-time virtual environment ---
if not exist ".venv-local\Scripts\python.exe" (
  echo Creating a Python environment - one time only...
  "!PY!" -m venv .venv-local >> "%LOG%" 2>&1
  if errorlevel 1 ( echo VENV_FAILED >> "%LOG%" & echo Could not create the environment - see run-local-log.txt & pause & exit /b 1 )
)
echo Installing dependencies - the first run takes a minute or two...
".venv-local\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r backend\requirements.txt >> "%LOG%" 2>&1
if errorlevel 1 ( echo PIP_FAILED >> "%LOG%" & echo Dependency install failed - see run-local-log.txt & pause & exit /b 1 )
echo DEPS_OK >> "%LOG%"

REM --- run: SQLite file + the prebuilt UI served by the API itself ---
set "DATABASE_URL=sqlite:///%~dp0quant-local.db"
set "DATABASE_URL=!DATABASE_URL:\=/!"
set "STATIC_DIR=%~dp0prebuilt-ui"
set DATA_MODE=auto
echo SERVER_STARTING >> "%LOG%"
echo.
echo ============================================================
echo  Quant Desk is starting:  http://localhost:8000
echo  Close this window or press Ctrl+C to stop it.
echo ============================================================
start "" cmd /c "timeout /t 10 /nobreak >nul & start http://localhost:8000"
cd backend
powershell -NoProfile -ExecutionPolicy Bypass -Command "& '..\.venv-local\Scripts\python.exe' -m uvicorn app.main:app --host 127.0.0.1 --port 8000 2>&1 | Tee-Object -FilePath '%LOG%' -Append"
pause
