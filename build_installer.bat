@echo off
rem Buduje dist\Open-FM-App-Windows-setup.exe (wymaga: Inno Setup 6 oraz zbudowanego dist\OpenFM – patrz build.bat)
cd /d "%~dp0"
set ISCC=
if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if "%ISCC%"=="" (
  echo Nie znaleziono Inno Setup 6: winget install JRSoftware.InnoSetup
  exit /b 1
)
"%ISCC%" installer.iss
