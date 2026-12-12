@echo off
chcp 65001 >nul
cd /d "%~dp0"
if /i "%~1"=="remove" goto remove
if not exist msix\layout\MoodleHomework\MoodleHomework.exe (
  echo Run build_msix.bat first.
  pause
  exit /b 1
)
reg query "HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\AppModelUnlock" /v AllowDevelopmentWithoutDevLicense 2>nul | findstr /i "0x1" >nul
if errorlevel 1 goto devmode
echo Installing the package from msix\layout for a test...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Add-AppxPackage -Register '%~dp0msix\layout\AppxManifest.xml'"
if errorlevel 1 goto fail
echo.
echo Installed. Open it from the Start menu and try: sign in, sync, the widget, and auto sync.
echo When you are done, remove it with:  test_msix.bat remove
pause
exit /b 0

:remove
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-AppxPackage | Where-Object { $_.InstallLocation -like '*\msix\layout' } | Remove-AppxPackage"
echo Removed the test install.
pause
exit /b 0

:devmode
echo Developer Mode is off. A test install of a package that is not signed needs it.
echo Turn on "Developer Mode" in the Settings page that opens now, then run this file again.
echo You can turn it off again after the test.
start "" "ms-settings:developers"
pause
exit /b 1
:fail
echo The test install failed. See the message above.
pause
exit /b 1
