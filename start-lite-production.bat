@echo off
rem CATER Lite PRODUCTION one-click entry.
rem Double-click: starts the existing CATER-Lite-Intake scheduled task on
rem demand (only when not already Running) and opens the loopback dashboard
rem for the exact production task root. A second double-click reuses both
rem processes. Works from any folder and from paths with spaces.
rem The daemon and dashboard keep their own windows, so this window closes
rem itself on success and stays open only when startup failed.
rem This is the Lite daemon + dashboard entry; the old Web entry remains
rem start-production.bat and is unrelated to this file.
rem Details: production doc "12-8" sections 1 and 4.
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title CATER Lite - PRODUCTION (manual start)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start-lite-production.ps1" %*
set "CATER_EXIT_CODE=%ERRORLEVEL%"
if not "%CATER_EXIT_CODE%"=="0" (
    echo.
    echo Startup FAILED. Review the messages above, fix the cause, then double-click again.
    echo.
    pause
)
exit /b %CATER_EXIT_CODE%
