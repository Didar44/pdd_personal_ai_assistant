@echo off
setlocal
cd /d "%~dp0"

py -3 -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 (
    py -3 -X utf8 app.py
    goto finish
)

for /f "delims=" %%I in ('where node.exe 2^>nul') do (
    if exist "%%~dpI..\..\python\python.exe" (
        "%%~dpI..\..\python\python.exe" -X utf8 app.py
        goto finish
    )
)

python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 (
    echo Python 3.10 or later is required. If it is installed, add it to PATH.
    goto finish
)
python -X utf8 app.py

:finish
if errorlevel 1 pause
