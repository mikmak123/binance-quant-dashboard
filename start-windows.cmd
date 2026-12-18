@echo off
setlocal
cd /d "%~dp0"
title Quant Desk - starting
set LOG=%~dp0run-log.txt
echo [%date% %time%] Quant Desk launcher > "%LOG%"

echo Checking for Docker...
where docker >nul 2>&1
if errorlevel 1 (
  echo DOCKER_NOT_INSTALLED >> "%LOG%"
  echo.
  echo Docker is not installed. Install Docker Desktop from https://www.docker.com/products/docker-desktop/
  echo then run this file again.
  pause
  exit /b 1
)
docker --version >> "%LOG%" 2>&1

docker info >nul 2>&1
if errorlevel 1 (
  echo Docker Desktop is not running - starting it...
  echo STARTING_DOCKER_DESKTOP >> "%LOG%"
  if exist "%ProgramFiles%\Docker\Docker\Docker Desktop.exe" start "" "%ProgramFiles%\Docker\Docker\Docker Desktop.exe"
  for /l %%i in (1,1,60) do (
    docker info >nul 2>&1 && goto :docker_ready
    timeout /t 3 /nobreak >nul
  )
  echo DOCKER_DID_NOT_START >> "%LOG%"
  echo Docker Desktop did not start within 3 minutes. Start it manually, then run this file again.
  pause
  exit /b 1
)
:docker_ready
echo DOCKER_READY >> "%LOG%"

echo Building and starting the app - the first run takes a few minutes...
powershell -NoProfile -ExecutionPolicy Bypass -Command "cmd /c 'docker compose up --build -d 2>&1' | ForEach-Object { $_; Add-Content -LiteralPath '%LOG%' -Value $_ }; exit $LASTEXITCODE"
if errorlevel 1 (
  echo COMPOSE_FAILED >> "%LOG%"
  echo Something went wrong - see run-log.txt
  pause
  exit /b 1
)
docker compose ps >> "%LOG%" 2>&1
echo APP_STARTED >> "%LOG%"
echo.
echo ============================================================
echo  Quant Desk is running:  http://localhost:8080
echo  API docs:               http://localhost:8080/api/docs
echo  Stop it with:           docker compose down
echo ============================================================
start "" http://localhost:8080
pause
