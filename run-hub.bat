@echo off
rem Bat Video Hub chay an (neu chua chay) va mo web UI. Tat: run-hub.bat stop
cd /d "%~dp0"
".venv\Scripts\python.exe" -m hub %*
if errorlevel 1 pause
