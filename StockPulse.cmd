@echo off
cd /d "%~dp0"
wsl.exe -d Ubuntu -u root --cd "%CD%" --exec /bin/bash stockpulse.sh %*
if errorlevel 1 (
  echo StockPulse failed. Check WSL Ubuntu and Docker.
  pause
  exit /b 1
)
if "%~1"=="" start "" http://127.0.0.1:58501
