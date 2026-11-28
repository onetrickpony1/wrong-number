@echo off
rem Double-click to install or update wrong-number on Windows. No admin rights needed.
rem It runs the same installer as the one-line command in the README.
powershell -NoProfile -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/onetrickpony1/wrong-number/main/install.ps1 | iex"
echo.
pause
