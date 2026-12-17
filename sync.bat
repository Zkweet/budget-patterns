@echo off
rem Обновить курсы, Binance, скины и акции без открытия приложения (для Планировщика заданий)
cd /d "%~dp0"
if not exist data mkdir data
.venv\Scripts\python.exe -X utf8 -m budget.sync >> data\sync.log 2>&1
