@echo off
setlocal
set "VOICE_PYTHON=%LOCALAPPDATA%\WorkspaceVoice\venv\Scripts\pythonw.exe"
set "WORKSPACE_VOICE_LAB=1"
if not exist "%VOICE_PYTHON%" goto missing

start "" "%VOICE_PYTHON%" -B "%~dp0app.py"
if errorlevel 1 goto failed
exit /b 0

:missing
echo Workspace Voice is not set up yet. See Setup in README.md.
pause
exit /b 1

:failed
echo Workspace Voice could not start. See README.md.
pause
exit /b 1
