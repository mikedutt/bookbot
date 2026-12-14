@echo off
rem Builds dist\Bookbot.exe on a Windows PC. Needs Python 3.12+ from python.org (tick "Add to PATH").
cd /d "%~dp0"
py -3 -m venv .venv || goto :error
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip || goto :error
pip install -r requirements.txt pyinstaller || goto :error
python -m pytest -q || goto :error
pyinstaller --noconfirm --clean packaging\bookbot.spec || goto :error
echo.
echo Done: dist\Bookbot.exe
exit /b 0
:error
echo Build failed.
exit /b 1
