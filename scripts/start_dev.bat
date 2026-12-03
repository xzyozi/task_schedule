@echo off
set PYTHONDONTWRITEBYTECODE=1
echo Starting development servers...

set "PROJECT_ROOT=%~dp0.."
pushd "%PROJECT_ROOT%"

IF EXIST ".venv\Scripts\activate.bat" (
    CALL ".venv\Scripts\activate.bat"
) ELSE IF EXIST "venv\Scripts\activate.bat" (
    CALL "venv\Scripts\activate.bat"
)

set "PYTHONPATH=%CD%\src;%PYTHONPATH%"

echo Starting Task Scheduler Application (FastAPI, auto-reload enabled)...
rem Development only: auto-reload is enabled. Start without --reload in normal operation (TSK-ADR-001 2.4).
python -B src/main.py --reload

popd

