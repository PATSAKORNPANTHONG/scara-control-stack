@echo off
setlocal

set CY_TOOLS_PATHS=C:\Users\Acer\ModusToolbox\tools_3.7
set PATH=%CY_TOOLS_PATHS%\modus-shell\bin;%PATH%

cd /d "%~dp0"

echo Building firmware with optimizations...
make build -j8

endlocal
