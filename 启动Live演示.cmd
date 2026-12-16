@echo off
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\photography.ps1" -Mode remote %*
if errorlevel 1 pause
