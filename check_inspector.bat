@echo off
rem Tests the live MCP server with the official MCP Inspector.
setlocal
cd /d "%~dp0"
set "PATH=%ProgramFiles%\nodejs;%PATH%"
where npx >nul 2>&1 && goto run
echo MCP Inspector needs Node.js, which is not installed.
choice /M "Install Node.js LTS from the official Windows package source now"
if errorlevel 2 goto end
winget install --id OpenJS.NodeJS.LTS -e --accept-source-agreements --accept-package-agreements || goto failed
where npx >nul 2>&1 || goto failed

:run
echo Running MCP Inspector against the live site. The first run downloads it, so allow a few minutes.
".venv\Scripts\python.exe" evals\check_inspector.py
goto end

:failed
echo Node.js could not be installed. The lines above say why.

:end
pause
