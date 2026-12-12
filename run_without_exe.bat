@echo off
cd /d "%~dp0"
py -3 -c "import requests, keyring, webview, websocket" 2>nul || py -3 -m pip install --user requests keyring pywebview websocket-client
start "" pyw -3 MoodleHomework.py
