@echo off
setlocal
if not exist "%~dp0.venv\Scripts\python.exe" goto system
"%~dp0.venv\Scripts\python.exe" "%~dp0ipod_transfer.py" %*
goto done
:system
python -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>nul
if errorlevel 1 goto launcher
python "%~dp0ipod_transfer.py" %*
goto done
:launcher
py -3 -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>nul
if errorlevel 1 goto missing
py -3 "%~dp0ipod_transfer.py" %*
goto done
:missing
echo Install Python 3.11 or newer to run iPod Transfer.
exit /b 1
:done
set "result=%errorlevel%"
if "%~1"=="" pause
exit /b %result%
