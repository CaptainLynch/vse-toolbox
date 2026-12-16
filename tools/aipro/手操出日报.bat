@setlocal DisableDelayedExpansion
@echo off
chcp 65001 >nul
set "localEntry=%~dp0vse_local.mjs"
if not exist "%localEntry%" set "localEntry=%~dp0tools\aipro\vse_local.mjs"
set "interactive="
if "%~1"=="" set "interactive=1"
if /i "%~1"=="report" goto resolve
if /i "%~1"=="verify" goto resolve
if /i "%~1"=="config" goto resolve
if /i "%~1"=="menu" goto resolve
if "%~2"=="" set "interactive=1"

:resolve
set "managedNode=%IDC_AI_MANAGED_NODE%"
if defined managedNode goto validate
set "managedNode=D:\IDC AI PRO\resources\bin\node.exe"
if exist "%managedNode%" goto validate
set "managedNode=%ProgramFiles%\IDC AI PRO\resources\bin\node.exe"

:validate
if not exist "%managedNode%" goto missingNode
if exist "%managedNode%\NUL" goto missingNode
if not exist "%localEntry%" goto missingEntry
if not defined interactive goto cli
if "%~1"=="" goto menu
"%managedNode%" "%localEntry%" menu "%~1"
goto menuResult

:menu
"%managedNode%" "%localEntry%" menu

:menuResult
set "localStatus=%ERRORLEVEL%"
if "%localStatus%"=="0" exit /b 0
goto failed

:cli
"%managedNode%" "%localEntry%" %*
exit /b %ERRORLEVEL%

:missingNode
>&2 echo 找不到 IDC AI Pro 受管 Node，请检查 IDC_AI_MANAGED_NODE 或安装目录。
set "localStatus=21"
goto failed

:missingEntry
>&2 echo 找不到手操工具 vse_local.mjs，请检查部署包目录。
set "localStatus=21"

:failed
if defined interactive pause
exit /b %localStatus%
