@echo off
rem Encrypted database backup (7-Zip AES-256) -> backup\budget.db.7z -> git commit + push
cd /d "%~dp0"
.venv\Scripts\python.exe -X utf8 -m budget.backup push
if "%~1"=="" pause
