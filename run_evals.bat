@echo off
rem Double-click while start.bat is running. Takes about 20 minutes on a free AI key.
cd /d "%~dp0"
echo Running 41 test conversations with the real AI. Keep both windows open.
".venv\Scripts\python.exe" evals\run_evals.py --require-llm --delay 15 --out evals\results-llm.json
pause
