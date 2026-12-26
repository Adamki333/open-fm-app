@echo off
rem Buduje dist\OpenFM\OpenFM.exe (wymaga: pip install -r requirements.txt)
cd /d "%~dp0"
python -m PyInstaller --noconfirm --clean --windowed --name OpenFM --icon openfm.ico ^
  --add-data "openfm.ico;." --exclude-module tkinter openfm_gui.py
