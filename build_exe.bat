@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === Building MoodleHomework.exe ===
where py >nul 2>nul
if errorlevel 1 goto nopython
echo [1/2] Installing the libraries and PyInstaller...
py -3 -m pip install --user --upgrade "requests>=2.32.5" "urllib3>=2.8" "certifi>=2026.10.18" keyring pywebview websocket-client winrt-runtime winrt-Windows.Foundation winrt-Windows.ApplicationModel winrt-Windows.UI.Notifications winrt-Windows.Data.Xml.Dom pyinstaller
if errorlevel 1 goto fail
echo [2/2] Building one file...
py -3 -m PyInstaller --noconfirm --clean --onefile --noconsole --name MoodleHomework --icon msix\app.ico ^
  --collect-submodules keyring --copy-metadata keyring --collect-all webview --collect-all winrt --runtime-hook rth_noconsole.py ^
  --add-data "ui.html;." --add-data "widget.html;." --add-data "guide.html;." --add-data "icon.png;." --add-data "msix\app.ico;." ^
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
