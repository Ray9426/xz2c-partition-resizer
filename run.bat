@echo off
rem XZ2C partition resizer - source launcher (no bundled Python needed)
setlocal
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python not found in PATH.
  echo Install Python 3.8+ ^(https://www.python.org^) or download the .exe from Releases.
  pause
  exit /b 1
)
python "%~dp0xz2c_gpt_resizer.py" %*
if errorlevel 1 pause
