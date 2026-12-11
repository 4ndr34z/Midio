@echo off
REM ============================================================================
REM Midio - Enkelt oppstartsskript for Windows 10 / 11 (dobbeltklikk eller CMD)
REM Starter prepare_sd_image.ps1 uten at Windows ExecutionPolicy blokkerer.
REM ============================================================================
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0prepare_sd_image.ps1" %*
if errorlevel 1 (
    echo.
    pause
)
