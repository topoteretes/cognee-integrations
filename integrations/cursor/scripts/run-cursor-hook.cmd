@echo off
rem Select the interpreter before starting the adapter. Do not retry a hook
rem after it has begun: prompt/tool capture can make durable state changes.
setlocal EnableExtensions
rem Run python3 rather than look it up: the Microsoft Store alias is on PATH
rem even when it is only a stub that exits with 9009.
python3 -c "" <nul >nul 2>nul
if errorlevel 1 goto use_python
python3 "%~dp0cursor_hook.py" %*
exit /b %errorlevel%

:use_python
python "%~dp0cursor_hook.py" %*
exit /b %errorlevel%
