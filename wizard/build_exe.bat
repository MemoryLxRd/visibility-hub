@echo off
setlocal EnableExtensions

cd /d "%~dp0.."

set "PYTHON_EXE="
set "PYTHON_ARG="

py -3 -c "import sys" >nul 2>&1
if %ERRORLEVEL%==0 (
    set "PYTHON_EXE=py"
    set "PYTHON_ARG=-3"
    goto :python_found
)

python -c "import sys" >nul 2>&1
if %ERRORLEVEL%==0 (
    set "PYTHON_EXE=python"
    goto :python_found
)

if not exist "%LOCALAPPDATA%\Python\bin\python.exe" goto :python_missing
"%LOCALAPPDATA%\Python\bin\python.exe" -c "import sys" >nul 2>&1
if %ERRORLEVEL%==0 (
    set "PYTHON_EXE=%LOCALAPPDATA%\Python\bin\python.exe"
    goto :python_found
)

:python_missing
echo [ERROR] Python 3 not found in PATH or %LOCALAPPDATA%\Python\bin\python.exe.
exit /b 1

:python_found
echo [INFO] Using Python: "%PYTHON_EXE%" %PYTHON_ARG%
"%PYTHON_EXE%" %PYTHON_ARG% -m PyInstaller --version >nul 2>&1
if %ERRORLEVEL% neq 0 (
    echo [ERROR] PyInstaller is not installed. Run: "%PYTHON_EXE%" %PYTHON_ARG% -m pip install -r wizard\requirements.txt
    exit /b 1
)

echo [INFO] Building portable visibility-hub-wizard.exe ...
"%PYTHON_EXE%" %PYTHON_ARG% -m PyInstaller ^
  --noconfirm ^
  --clean ^
  --onefile ^
  --console ^
  --name visibility-hub-wizard ^
  --distpath wizard\dist ^
  --workpath wizard\build ^
  --specpath wizard\build ^
  --paths "%CD%" ^
  --add-data "%CD%\locales;locales" ^
  --add-data "%CD%\server;server" ^
  --add-data "%CD%\.env.example;." ^
  --add-data "%CD%\wizard\wizard.env.example;wizard" ^
  --collect-submodules rich ^
  --hidden-import paramiko ^
  --hidden-import httpx ^
  --hidden-import dotenv ^
  "%CD%\wizard\main.py"

if %ERRORLEVEL% neq 0 (
    echo [ERROR] PyInstaller build failed with code %ERRORLEVEL%.
    exit /b %ERRORLEVEL%
)

echo [OK] Build succeeded: %CD%\wizard\dist\visibility-hub-wizard.exe
exit /b 0
