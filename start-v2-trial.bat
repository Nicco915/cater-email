@echo off
rem CATER V2 trial one-click entry.
rem Double-click: starts scripts\v2-daemon.py for runtime\v2-trial and opens
rem the loopback dashboard on port 8781. A second double-click reuses a
rem running V2 daemon and refuses a second consumer.
rem This file never starts, stops, or reads the Lite scheduled task, and it
rem never uses Lite's root, port 8780, or production config.
rem The daemon and dashboard keep their own windows. This window closes on
rem success and stays open only when startup failed.
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title CATER V2 - trial (manual start)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start-v2-trial.ps1" %*
set "CATER_EXIT_CODE=%ERRORLEVEL%"
if not "%CATER_EXIT_CODE%"=="0" (
    echo.
    echo Startup FAILED. Review the messages above, fix the cause, then double-click again.
    echo.
    pause
)
exit /b %CATER_EXIT_CODE%
