@echo off
setlocal
pushd "%~dp0" || exit /b 1

echo [1/3] Checking the local Python environment...
if exist ".venv\Scripts\python.exe" goto check_venv

py -3 -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>&1
if errorlevel 1 goto try_python
py -3 -m venv .venv || goto failed
goto check_venv

:try_python
python -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>&1
if errorlevel 1 goto missing_python
python -m venv .venv || goto failed

:check_venv
".venv\Scripts\python.exe" -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>&1
if errorlevel 1 goto invalid_venv

echo [2/3] Installing the build dependencies in .venv...
".venv\Scripts\python.exe" -m pip install -r requirements-build.txt || goto failed

echo [3/3] Building the Windows application...
".venv\Scripts\python.exe" build_app.py || goto failed

echo.
echo Build complete. Open the dist folder to find the .exe.
popd
pause
exit /b 0

:missing_python
echo Install Python 3.10 or newer from https://www.python.org/downloads/windows/ and try again.
goto failed

:invalid_venv
echo The .venv folder does not contain a working Python 3.10 or newer.
echo Use a newly extracted copy of the Windows build kit to create a fresh environment.

:failed
echo.
echo Build failed. The error is shown above.
popd
pause
exit /b 1
