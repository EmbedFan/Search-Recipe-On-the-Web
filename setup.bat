@echo off
rem ============================================================================
rem  SearchRecipeOnWeb - virtual-environment generator / installer
rem ----------------------------------------------------------------------------
rem  Creates (or reuses) .venv, upgrades pip, and installs everything from
rem  requirements.txt into it - including the pinned DDGS metasearch library
rem  (ddgs==9.16.1) plus openai and pydantic.
rem
rem  Usage:  setup.bat            (install / update into .venv)
rem          setup.bat --recreate (delete .venv and rebuild it from scratch)
rem          setup.bat --help     (show this help)
rem  After it finishes, run:  .venv\Scripts\activate
rem ============================================================================
setlocal EnableDelayedExpansion
cd /d "%~dp0"

set "RECREATE="
if /i "%~1"=="--recreate" set "RECREATE=1"
if /i "%~1"=="--help" goto :help
if /i "%~1"=="-h" goto :help
if /i "%~1"=="/?" goto :help
if not "%~1"=="" if not defined RECREATE (
    echo Unknown option: %~1
    echo Run "setup.bat --help" for usage.
    exit /b 2
)

rem --- Locate Python 3.12+ -----------------------------------------------------
set "PY="
where py >nul 2>&1 && set "PY=py -3"
if not defined PY (
    where python >nul 2>&1 && set "PY=python"
)
if not defined PY (
    echo [ERROR] Python 3.12+ not found on PATH ^(tried "py -3" and "python"^).
    echo Install Python 3.12 or newer from https://www.python.org/downloads/
    echo and re-run setup.bat.
    exit /b 1
)
for /f "tokens=2 delims=." %%v in ('%PY% --version 2^>^&1') do set "PYVER=%%v"
echo Using Python from: %PY%  (version %PYVER% line)

rem --- Create (or recreate) the virtual environment ---------------------------
if defined RECREATE if exist ".venv" (
    echo Recreating .venv ^(deleting existing environment^)...
    rmdir /s /q ".venv"
    if exist ".venv" (
        echo [ERROR] Could not delete .venv - close any shell using it and retry.
        exit /b 1
    )
)
if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment in .venv ...
    %PY% -m venv .venv || goto :fail
) else (
    echo Reusing existing .venv
)

call ".venv\Scripts\activate.bat" || goto :fail

echo.
echo Upgrading pip ...
python -m pip install --upgrade pip || goto :fail

echo.
echo Installing dependencies from requirements.txt ^(ddgs, openai, pydantic^) ...
python -m pip install -r requirements.txt || goto :fail

echo.
echo Verifying installation ...
python -c "import ddgs, openai, pydantic; print('ddgs', ddgs.__version__); print('openai', openai.__version__); print('pydantic', pydantic.__version__)" || goto :fail

echo.
echo [OK] Virtual environment ready: .venv
echo Activate it with:  .venv\Scripts\activate
echo Then run e.g.:     python recipe_search.py "csirkepaprikás" --count 5
exit /b 0

:fail
echo.
echo [ERROR] Setup failed - see the message above.
exit /b 1

:help
type "%~f0"
exit /b 0
