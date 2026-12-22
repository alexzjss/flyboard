@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_flyboard.ps1" %*
exit /b %errorlevel%
