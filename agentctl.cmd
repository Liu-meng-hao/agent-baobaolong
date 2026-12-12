@echo off
rem agentctl - console entry without installing the package.
rem Equivalent to: python -m cli.main ...
setlocal
pushd "%~dp0"
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" -m cli.main %*
set "CODE=%ERRORLEVEL%"
popd
exit /b %CODE%
