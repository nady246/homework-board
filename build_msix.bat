@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
echo === Building the Microsoft Store package (MSIX) ===
where py >nul 2>nul
if errorlevel 1 goto nopython
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)"
if errorlevel 1 goto oldpython

echo [1/6] Checking msix\store_identity.txt...
py -3 msix\make_manifest.py
if errorlevel 1 goto stop

echo [2/6] Finding MakeAppx from the Windows SDK...
set "MAKEAPPX="
for /f "delims=" %%F in ('dir /b /s "%ProgramFiles(x86)%\Windows Kits\10\bin\makeappx.exe" 2^>nul ^| findstr /i "\\x64\\"') do set "MAKEAPPX=%%F"
if not defined MAKEAPPX goto nosdk
set "MAKEPRI="
for /f "delims=" %%F in ('dir /b /s "%ProgramFiles(x86)%\Windows Kits\10\bin\makepri.exe" 2^>nul ^| findstr /i "\\x64\\"') do set "MAKEPRI=%%F"
if not defined MAKEPRI goto nosdk
echo Using "%MAKEAPPX%"

echo [3/6] Installing the libraries and PyInstaller...
py -3 -m pip install --user --upgrade "requests>=2.32.5" "urllib3>=2.8" "certifi>=2026.10.18" keyring pywebview websocket-client winrt-runtime winrt-Windows.Foundation winrt-Windows.ApplicationModel winrt-Windows.UI.Notifications winrt-Windows.Data.Xml.Dom pyinstaller
if errorlevel 1 goto fail

echo [4/6] Building the app folder...
py -3 -m PyInstaller --noconfirm --clean --onedir --noconsole --name MoodleHomework --icon msix\app.ico ^
  --collect-submodules keyring --copy-metadata keyring --collect-all webview --collect-all winrt --runtime-hook rth_noconsole.py ^
  --add-data "ui.html;." --add-data "widget.html;." --add-data "guide.html;." --add-data "icon.png;." --add-data "msix\app.ico;." ^
  MoodleHomework.py
if errorlevel 1 goto fail
if not exist dist\MoodleHomework\MoodleHomework.exe goto fail
copy /y dist\MoodleHomework\MoodleHomework.exe dist\MoodleHomework\MoodleHomeworkStartup.exe >nul

echo [5/6] Checking the built app...
set "ST=%TEMP%\moodlehomework-selftest.txt"
if exist "%ST%" del "%ST%"
start "" /wait dist\MoodleHomework\MoodleHomework.exe --selftest "%ST%"
if not exist "%ST%" goto selftestfail
findstr /b /c:"OK" "%ST%" >nul
if errorlevel 1 goto selftestfail
echo The built app passed its check.

echo [6/6] Packing MoodleHomework.msix...
if exist msix\layout\MoodleHomework rmdir /s /q msix\layout\MoodleHomework
if exist msix\layout\Assets rmdir /s /q msix\layout\Assets
xcopy /e /i /q /y dist\MoodleHomework msix\layout\MoodleHomework >nul
if errorlevel 1 goto fail
xcopy /e /i /q /y msix\Assets msix\layout\Assets >nul
if errorlevel 1 goto fail
rem resources.pri lets Windows pick the logo size it needs (taskbar, Start, tiles), from Assets only.
set "PRI=%TEMP%\moodlehomework-pri"
if exist "%PRI%" rmdir /s /q "%PRI%"
mkdir "%PRI%\stage"
xcopy /e /i /q /y msix\Assets "%PRI%\stage\Assets" >nul
copy /y msix\layout\AppxManifest.xml "%PRI%\stage\AppxManifest.xml" >nul
"%MAKEPRI%" createconfig /cf "%PRI%\priconfig.xml" /dq he-IL_en-US /pv 10.0.0 /o
if errorlevel 1 goto fail
"%MAKEPRI%" new /pr "%PRI%\stage" /cf "%PRI%\priconfig.xml" /mn "%PRI%\stage\AppxManifest.xml" /of msix\layout\resources.pri /o
if errorlevel 1 goto fail
if exist MoodleHomework.msix del MoodleHomework.msix
"%MAKEAPPX%" pack /o /d msix\layout /p MoodleHomework.msix
if errorlevel 1 goto fail
echo.
echo Done: MoodleHomework.msix is in this folder.
echo To try it on this computer first, run test_msix.bat. To publish, upload it in Partner Center (see store-guide.html).
pause
exit /b 0

:nopython
echo Python was not found. Install Python 3 from python.org (tick "Add python.exe to PATH"), then run this file again.
pause
exit /b 1
:oldpython
echo Python 3.9 or newer is needed. Install the latest Python 3 from python.org, then run this file again.
pause
exit /b 1
:nosdk
echo MakeAppx was not found. Install the Windows SDK, then run this file again:
echo https://developer.microsoft.com/windows/downloads/windows-sdk/
start "" "https://developer.microsoft.com/windows/downloads/windows-sdk/"
pause
exit /b 1
:selftestfail
echo The built app failed its check:
if exist "%ST%" type "%ST%"
echo Send this message to whoever gave you the code.
pause
exit /b 1
:stop
pause
exit /b 1
:fail
echo Something failed. See the message above.
pause
exit /b 1
