@echo off
setlocal
set "APP_ROOT=%~dp0..\.."
set "PYTHON=%APP_ROOT%\tmp\scara_studio_venv\Scripts\python.exe"
if not exist "%PYTHON%" (
  echo SCARA Studio workspace environment is missing.
  pause
  exit /b 1
)
pushd "%~dp0"
"%PYTHON%" "%~dp0launcher.py"
set "APP_EXIT=%ERRORLEVEL%"
popd
exit /b %APP_EXIT%
