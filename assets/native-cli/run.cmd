@echo off
rem 命令行入口：按 环境变量 -> PATH -> py 启动器 的顺序找解释器
setlocal
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"

if defined MCGS_PYTHON goto use_configured

"%SystemRoot%\System32\where.exe" python >nul 2>nul
if not errorlevel 1 goto use_path

if exist "%SystemRoot%\py.exe" goto use_launcher

echo 需要 Python 3.11 或更高版本；可用环境变量 MCGS_PYTHON 指定完整路径。 1>&2
exit /b 3

:use_configured
"%MCGS_PYTHON%" "%~dp0scripts\mcgs_file.py" %*
exit /b %errorlevel%

:use_path
python "%~dp0scripts\mcgs_file.py" %*
exit /b %errorlevel%

:use_launcher
"%SystemRoot%\py.exe" -3 "%~dp0scripts\mcgs_file.py" %*
exit /b %errorlevel%
