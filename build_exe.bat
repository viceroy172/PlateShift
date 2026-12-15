@echo off
rem builds dist\PlateShift.exe (needs: py -m venv .venv && .venv\Scripts\pip install pyinstaller==6.22.3, as the released apps are built)
cd /d "%~dp0"
.venv\Scripts\python.exe packaging\version_info.py build\version_info.txt
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onefile --windowed --name PlateShift --icon "%~dp0packaging\icon.ico" ^
  --version-file "%~dp0build\version_info.txt" --paths . --add-data "%~dp0plateshift\data;plateshift\data" --workpath build --distpath dist --specpath build packaging\plateshift_app.py
