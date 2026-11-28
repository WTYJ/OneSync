@echo off
setlocal
pushd "%~dp0" || exit /b 1

set "qt_check=from PySide6 import QtWidgets"
set "qt_python=.venv\Scripts\python.exe"
%qt_python% -c "%qt_check%" >nul 2>&1
if not errorlevel 1 goto run
set "qt_python=py -3"
%qt_python% -c "%qt_check%" >nul 2>&1
if not errorlevel 1 goto run
set "qt_python=python"
%qt_python% -c "%qt_check%" >nul 2>&1
if not errorlevel 1 goto run

echo Set up the Qt environment using the steps in README.md.
popd
pause
exit /b 1

:run
%qt_python% sync_qt.py %*
set "app_result=%errorlevel%"
popd
if not "%app_result%"=="0" (
    echo Qt exited with status %app_result%.
    pause
)
exit /b %app_result%
