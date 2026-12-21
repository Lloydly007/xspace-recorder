@echo off
setlocal
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw "%~dp0xspace_gui.py"
) else (
    python "%~dp0xspace_gui.py"
)
