@echo off
cd /d "%~dp0"
start "" http://127.0.0.1:8501
.venv\Scripts\python.exe -m streamlit run app.py
