@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === Building MoodleHomework.exe ===
where py >nul 2>nul
if errorlevel 1 goto nopython
echo [1/2] Installing requests, keyring, pywebview, websocket-client and PyInstaller...
py -3 -m pip install --user --upgrade requests keyring pywebview websocket-client pyinstaller
if errorlevel 1 goto fail
echo [2/2] Building one file...
py -3 -m PyInstaller --noconfirm --clean --onefile --noconsole --name MoodleHomework --icon msix\app.ico ^
  --collect-submodules keyring --copy-metadata keyring --collect-all webview ^
  --add-data "ui.html;." --add-data "widget.html;." --add-data "guide.html;." ^
  MoodleHomework.py
if errorlevel 1 goto fail
copy /y dist\MoodleHomework.exe . >nul
echo.
echo Done: MoodleHomework.exe is in this folder. That one file is all your friends need.
pause
exit /b 0
:nopython
echo Python was not found. Install Python 3 from python.org, then run this file again.
pause
exit /b 1
:fail
echo Something failed. See the message above.
pause
exit /b 1
