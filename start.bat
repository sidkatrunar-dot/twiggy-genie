@echo off
rem Double-click to set up, test and start Twiggy Genie on Windows.
setlocal
cd /d "%~dp0"
set "LOG=setup.log"
echo Twiggy Genie setup > "%LOG%"

rem Failures are caught with "||" and "&&", because "if errorlevel 1" misses negative exit codes.
rem Our packages have ready-made builds for Python 3.10 to 3.14, not for 3.15 yet.
set "OK=import sys; sys.exit(not (3,10) <= sys.version_info[:2] <= (3,14))"
if not exist ".venv\Scripts\python.exe" goto findpython
".venv\Scripts\python.exe" -c "%OK%" >nul 2>&1 && goto install
echo The existing environment uses an unsupported Python. It will be rebuilt.

:findpython
set "PY="
call :try py -3.13
call :try py -3.14
call :try py -3.12
call :try python
if defined PY goto makeenv
echo Python 3.13 is needed. It installs next to your current Python and changes nothing else.
choice /M "Install Python 3.13 now"
if errorlevel 2 goto nopython
echo Installing Python 3.13. This can take a minute...
py install 3.13
call :try py -3.13
if not defined PY goto nopython

:makeenv
%PY% --version >> "%LOG%" 2>&1
echo [1/4] Creating a private Python environment...
%PY% -m venv --clear .venv >> "%LOG%" 2>&1 || goto failed
".venv\Scripts\python.exe" -c "%OK%" >> "%LOG%" 2>&1 || goto failed

:install
echo [2/4] Installing packages. The first time can take a few minutes...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements-dev.txt >> "%LOG%" 2>&1 || goto failed

echo [3/4] Running the tests...
".venv\Scripts\python.exe" -m pytest -q >> "%LOG%" 2>&1 || goto failed
echo       All tests passed.

".venv\Scripts\python.exe" -m app.agent.check

echo [4/4] Starting. Open http://localhost:8000 in your browser.
echo       Keep this window open. Press Ctrl+C to stop.
echo SETUP OK >> "%LOG%"
".venv\Scripts\python.exe" -m app
pause
exit /b 0

:nopython
echo Python 3.13 was not found. Install it from python.org, then run this file again.
echo NO SUPPORTED PYTHON FOUND >> "%LOG%"
pause
exit /b 1

:failed
echo Something failed. The details are in setup.log.
echo SETUP FAILED >> "%LOG%"
pause
exit /b 1

:try
rem Remember the first Python command that has a supported version.
if defined PY exit /b 0
%* -c "%OK%" >nul 2>&1 && set "PY=%*"
exit /b 0
