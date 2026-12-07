@echo off
setlocal
set "UV_BIN=uv.exe"
where.exe uv.exe >nul 2>nul
if not errorlevel 1 goto run
set "UV_BIN=%USERPROFILE%\.local\bin\uv.exe"
if exist "%UV_BIN%" goto run
echo Install uv first: 1>&2
echo powershell -ExecutionPolicy Bypass -c "irm https://astral.sh/uv/install.ps1 | iex" 1>&2
exit /b 1

:run
"%UV_BIN%" run "%~dp0handwriting.py" %*
exit /b %ERRORLEVEL%
