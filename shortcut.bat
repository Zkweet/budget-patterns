@echo off
chcp 65001 >nul
rem Создаёт ярлык «Мой капитал» на рабочем столе (и рисует значок). Запускать после setup.bat.
cd /d "%~dp0"
.venv\Scripts\python.exe -X utf8 launch.pyw --install || goto :error
echo.
echo Готово: ярлык «Мой капитал» на рабочем столе.
pause
exit /b 0
:error
echo.
echo Не получилось создать ярлык. Сначала запусти setup.bat.
pause
exit /b 1
