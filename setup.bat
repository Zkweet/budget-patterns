@echo off
chcp 65001 >nul
rem Первый запуск: создаёт окружение Python и ставит зависимости
cd /d "%~dp0"
py -3 -m venv .venv || goto :error
.venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements.txt || goto :error
echo.
echo Готово. Запуск: run.bat
pause
exit /b 0
:error
echo.
echo Ошибка установки. Если путь к папке очень длинный, перенеси проект ближе к корню диска (например, C:\budget).
pause
exit /b 1
