@echo off
rem Run one hook: run-codex-hook.cmd <script.py> [args].
rem Codex starts commandWindows with the session's shell. That is usually
rem Windows PowerShell, which cannot parse `||`, so the choice between the py
rem launcher and python is made here, where cmd.exe always reads it.
setlocal EnableExtensions DisableDelayedExpansion
py -3 "%~dp0hook_runner.py" "%~dp0%~1" %2 %3 %4 || python "%~dp0hook_runner.py" "%~dp0%~1" %2 %3 %4
exit /b %errorlevel%
