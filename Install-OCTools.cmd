@echo off
rem Double-click to install/update the OpenCore tools. Extra arguments are passed on, e.g.  Install-OCTools.cmd -Only partmgr
net session >nul 2>&1
if %errorlevel% equ 0 goto run
if "%~1"=="" (
    powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0'"
) else (
    powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0' -ArgumentList '%*'"
)
exit /b
:run
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install-OCTools.ps1" %*
pause
