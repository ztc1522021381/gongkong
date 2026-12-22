@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
setlocal enabledelayedexpansion
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo [X] .venv not found.
  echo     uv venv --python 3.12 .venv
  echo     uv pip install -r requirements.txt
  pause
  exit /b 1
)

rem ---- 1. model proxy: reuse DSH's signed-in model, no extra API key ----
if not exist "out" mkdir "out"
if "%PROXY_TOKEN%"=="" (
  for /f "usebackq delims=" %%T in (`".venv\Scripts\python.exe" -c "import os, pathlib, secrets; p=pathlib.Path('out/proxy.token'); p.parent.mkdir(parents=True,exist_ok=True); t=p.read_text(encoding='utf-8').strip() if p.exists() else ''; (t or (p.write_text(secrets.token_urlsafe(24),encoding='utf-8'), os.name!='nt' and os.chmod(p,0o600))); print(p.read_text(encoding='utf-8').strip())"`) do set "PROXY_TOKEN=%%T"
)
powershell -NoProfile -ExecutionPolicy Bypass -Command "$up=$false; try { $c=New-Object Net.Sockets.TcpClient; $c.Connect('127.0.0.1',18080); $up=$true; $c.Close() } catch {}; if (-not $up) { Start-Process -FilePath '.venv\Scripts\python.exe' -ArgumentList 'proxy.py','--dsh','--port','18080' -WindowStyle Hidden -WorkingDirectory (Get-Location).Path; Start-Sleep -Seconds 3; Write-Host '[proxy] started on 127.0.0.1:18080' } else { Write-Host '[proxy] already running' }"

set "ARGS=%*"
if "%ARGS%"=="" set "ARGS=--demo"

echo.
echo === plc-lab ^> %ARGS% ===
if /i "%ARGS%"=="--drill" (
  .venv\Scripts\python.exe drill.py
) else if /i "%ARGS%"=="--web" (
  start "" http://127.0.0.1:7860/
  .venv\Scripts\python.exe web.py
) else (
  .venv\Scripts\python.exe cli.py %ARGS%
)
set "RC=%ERRORLEVEL%"

echo.
echo [exit %RC%]  audit: out\audit.jsonl
pause
exit /b %RC%