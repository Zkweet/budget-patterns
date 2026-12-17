@echo off
rem Учебная копия на демо-базе с синтетическими данными (порт 8502, настоящая база не трогается)
cd /d "%~dp0"
if not exist data\demo.db .venv\Scripts\python.exe -X utf8 -m budget.demo
set BUDGET_DB=%~dp0data\demo.db
start "" http://127.0.0.1:8502
.venv\Scripts\python.exe -X utf8 -m streamlit run app.py --server.port 8502
