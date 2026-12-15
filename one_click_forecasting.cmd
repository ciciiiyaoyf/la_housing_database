@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    echo Missing project Python. See docs\forecasting_walkthrough.md for setup.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" one_click_forecasting.py %*
set "forecast_exit=%errorlevel%"
if "%~1"=="" pause
exit /b %forecast_exit%
