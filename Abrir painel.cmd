@echo off
setlocal
where pyw.exe >nul 2>nul
if not errorlevel 1 (
    start "" pyw.exe -3 -B "%~dp0painel.py" %*
    exit /b
)
where pythonw.exe >nul 2>nul
if not errorlevel 1 (
    start "" pythonw.exe -B "%~dp0painel.py" %*
    exit /b
)
echo Instale Python 3.11 ou mais recente com Tk.
pause
exit /b 1