@echo off
setlocal EnableExtensions
rem ===========================================================================
rem  PiezoScanner launcher. Double-click to start.
rem
rem    PiezoScanner.bat            start (sets itself up on the first run and
rem                                reinstalls packages when they change)
rem    PiezoScanner.bat update     git pull, then start
rem    PiezoScanner.bat shortcut   put a PiezoScanner shortcut on the desktop
rem    PiezoScanner.bat console    start with a console (shows any errors)
rem ===========================================================================
cd /d "%~dp0"
set "VENV=%~dp0.venv"
set "PY=%VENV%\Scripts\python.exe"
set "STAMP=%VENV%\pyproject.installed"

if /i "%~1"=="update" call :update || goto :fail
if not exist "%PY%" call :create || goto :fail
fc /b "pyproject.toml" "%STAMP%" >nul 2>&1 || call :install || goto :fail

if /i "%~1"=="shortcut" goto :shortcut
if /i "%~1"=="console" goto :console
start "" "%VENV%\Scripts\piezoscanner-gui.exe"
exit /b 0

:console
"%PY%" -m piezoscanner
pause
exit /b

:update
where git >nul 2>&1 || (echo git was not found on PATH. & exit /b 1)
echo Updating from GitHub...
git pull --ff-only
exit /b

:create
echo First run: creating the Python environment in .venv ...
where uv >nul 2>&1 || goto :create_py
uv venv "%VENV%"
exit /b
:create_py
where py >nul 2>&1 || goto :create_python
py -3 -m venv "%VENV%"
exit /b
:create_python
where python >nul 2>&1 || (echo Python 3.10 or newer is required: https://www.python.org/downloads/ & exit /b 1)
python -m venv "%VENV%"
exit /b

:install
echo Installing PiezoScanner and its packages (needs internet, about a minute)...
where uv >nul 2>&1 || goto :install_pip
uv pip install --python "%PY%" -e .
goto :install_done
:install_pip
"%PY%" -m ensurepip --upgrade >nul 2>&1
"%PY%" -m pip install --disable-pip-version-check -e .
:install_done
if errorlevel 1 exit /b 1
copy /y "pyproject.toml" "%STAMP%" >nul
exit /b 0

:shortcut
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$s = (New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop') + '\PiezoScanner.lnk');" ^
  "$s.TargetPath = '%~dp0PiezoScanner.bat'; $s.WorkingDirectory = '%~dp0'; $s.WindowStyle = 7;" ^
  "$s.IconLocation = '%VENV%\Scripts\piezoscanner-gui.exe,0'; $s.Description = 'PiezoScanner'; $s.Save()"
if errorlevel 1 goto :fail
echo A PiezoScanner shortcut is now on the desktop.
pause
exit /b 0

:fail
echo.
echo PiezoScanner could not start. See the messages above.
pause
exit /b 1
