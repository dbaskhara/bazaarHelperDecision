@echo off
rem Bazaar run helper: starts the local server and opens the page.
cd /d "%~dp0"
if not exist data\cards.json python build_data.py
start "" http://127.0.0.1:8765
python server.py
