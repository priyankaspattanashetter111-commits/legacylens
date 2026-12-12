@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 goto use_python
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 goto use_python
py -3 legacylens.py %*
goto finish
:use_python
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 goto missing
python legacylens.py %*
goto finish
:missing
echo Install Python 3.10 or newer, then launch LegacyLens again.
pause
exit /b 1
:finish
if errorlevel 1 pause
