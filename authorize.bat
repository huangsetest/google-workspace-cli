@echo off
chcp 65001 >nul
setlocal
title Google Workspace 授权

REM ============================================================
REM  Google Workspace 一次性授权（Gmail / Drive / Calendar / Tasks）
REM  双击运行。前台窗口跑，进程不会被回收，端口能稳定监听。
REM ============================================================

echo.
echo ================================================
echo   Google Workspace 授权
echo   Gmail / Drive / Calendar / Tasks
echo ================================================
echo.

REM ---- 找 Python：优先命令行参数，其次 PATH
set "PY=%~1"
if not "%PY%"=="" goto have_py
set "PY="
for /f "delims=" %%I in ('where python 2^>nul') do if not defined PY set "PY=%%I"
:have_py
if "%PY%"=="" (
  echo [错误] 找不到 python。请安装 Python 3.9+ 并加入 PATH，
  echo        或把 python.exe 拖到本文件上运行。
  pause
  exit /b 2
)

REM ---- 默认路径（可用环境变量覆盖）
if "%GWS_CLIENT_SECRET%"=="" set "GWS_CLIENT_SECRET=%USERPROFILE%\.config\workspace-mcp\client_secret.json"
if "%GWS_TOKEN%"==""        set "GWS_TOKEN=%USERPROFILE%\.config\workspace-mcp\token.json"
if "%GWS_EMAIL%"==""        set "GWS_EMAIL="

if not exist "%GWS_CLIENT_SECRET%" (
  echo [错误] 找不到 client_secret：
  echo        %GWS_CLIENT_SECRET%
  echo.
  echo 请在 GCP Console 创建「桌面应用」类型的 OAuth 客户端，
  echo 下载 JSON 放到上述路径，或用 GWS_CLIENT_SECRET 环境变量指定。
  pause
  exit /b 2
)

echo  client_secret : %GWS_CLIENT_SECRET%
echo  token 输出    : %GWS_TOKEN%
echo.

set "URLFILE=%TEMP%\gws_auth_url.txt"

"%PY%" "%~dp0scripts\gws_auth.py" ^
  --client-secret "%GWS_CLIENT_SECRET%" ^
  --token-out "%GWS_TOKEN%" ^
  --email "%GWS_EMAIL%" ^
  --port 8088 ^
  --timeout 600 ^
  --scopes full ^
  --url-file "%URLFILE%" ^
  --open-browser

if errorlevel 1 (
  echo.
  echo [失败] 退出码 %errorlevel%
  echo        授权链接已保存到 %URLFILE%，可手动打开重试。
  pause
  exit /b %errorlevel%
)

echo.
echo [成功] token 已保存到 %GWS_TOKEN%
echo.
pause
