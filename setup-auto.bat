@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0" || exit /b 1
set "SYS=%SystemRoot%\System32"
set "RUNTIME=.cache\shimiao-python-3.12.16"
set "CHECK=import sys, venv, ensurepip, ssl; sys.exit(not ((3,10) <= sys.version_info[:2] <= (3,13)))"
set "EXE="
for %%P in (".venv\Scripts\python.exe" "%RUNTIME%\python.exe" "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" "%LOCALAPPDATA%\Programs\Python\Python311\python.exe") do (
  if not defined EXE if exist "%%~P" (
    "%%~P" -I -B -c "%CHECK%" >nul 2>nul && set "EXE=%%~P"
  )
)
if defined EXE goto run
rem Skip Windows Store aliases and do not look up executables in the current directory.
for %%P in (python.exe) do set "CANDIDATE=%%~$PATH:P"
if defined CANDIDATE if /i not "%CANDIDATE%"=="%LOCALAPPDATA%\Microsoft\WindowsApps\python.exe" (
  "%CANDIDATE%" -I -B -c "%CHECK%" >nul 2>nul && set "EXE=%CANDIDATE%"
)
if defined EXE goto run
rem https://github.com/astral-sh/python-build-standalone/releases/download/20261215/SHA256SUMS
set "ARCH=%PROCESSOR_ARCHITECTURE%"
if defined PROCESSOR_ARCHITEW6432 set "ARCH=%PROCESSOR_ARCHITEW6432%"
if /i "%ARCH%"=="AMD64" (
  set "CPU=x86_64"
  set "DIGEST=51ce1061f62891598a63d3adefd55d4e6381ac82f2d2dbc7fe352511789831da"
) else if /i "%ARCH%"=="ARM64" (
  set "CPU=aarch64"
  set "DIGEST=64477f2573a4acc1c61310ea50e5d02320da04c0529a61e1f93bc52325b53fcc"
) else goto unavailable
if not exist "%SYS%\curl.exe" goto unavailable
if not exist "%SYS%\tar.exe" goto unavailable
if exist "%RUNTIME%" goto unavailable
set "STAGE=.cache\bootstrap-%RANDOM%-%RANDOM%-%RANDOM%"
mkdir "%STAGE%" || goto unavailable
echo 正在为拾秒下载独立运行环境，文件只放在项目的 .cache 里。
set "ARCHIVE=%STAGE%\python.tgz"
"%SYS%\curl.exe" -qfL --proto "=https" --proto-redir "=https" --connect-timeout 20 --max-time 600 --retry 2 -o "%ARCHIVE%" "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.12.16%%2B20261215-%CPU%-pc-windows-msvc-install_only_stripped.tar.gz" || goto failed
"%SYS%\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -Command "if ((Get-FileHash -LiteralPath $env:ARCHIVE -Algorithm SHA256 -ErrorAction Stop).Hash -ne $env:DIGEST) { exit 1 }" || goto failed
"%SYS%\tar.exe" -xzf "%ARCHIVE%" -C "%STAGE%" || goto failed
"%STAGE%\python\python.exe" -I -B -c "%CHECK%" || goto failed
move "%STAGE%\python" "%RUNTIME%" >nul || goto failed
rmdir /s /q "%STAGE%"
set "EXE=%RUNTIME%\python.exe"
:run
"%EXE%" -EsB -X utf8 setup_auto.py %*
if errorlevel 1 goto error
exit /b 0
:failed
rmdir /s /q "%STAGE%"
echo 运行环境下载、校验或解压失败。请检查网络和可用磁盘空间。
:unavailable
echo 也可以先安装 Python 3.12，再重新打开本文件。
:error
pause
exit /b 1
