# 工业智能体初级 - one-click launcher
# Ensures the model proxy and the web console are running, then opens the browser.
# Already-running services are reused, so double-clicking repeatedly is safe.

$ErrorActionPreference = "Continue"
$base = Split-Path -Parent $MyInvocation.MyCommand.Path
$py   = Join-Path $base ".venv\Scripts\python.exe"
$url  = "http://127.0.0.1:7860/"

function Test-Port([int]$p) {
    try {
        $c = New-Object Net.Sockets.TcpClient
        $c.Connect("127.0.0.1", $p)
        $c.Close()
        return $true
    } catch { return $false }
}

if (-not (Test-Path $py)) {
    Add-Type -AssemblyName System.Windows.Forms
    [System.Windows.Forms.MessageBox]::Show(
        "Python 虚拟环境没找到：`n$py`n`n请先在项目目录运行 setup.ps1 或 run.bat 生成 .venv。",
        "工业智能体初级", "OK", "Error") | Out-Null
    exit 1
}

# 1) model proxy on 18080 (reuses the model already signed in to DSH)
if (-not (Test-Port 18080)) {
    Start-Process -FilePath $py `
        -ArgumentList "proxy.py","--dsh","--port","18080" `
        -WorkingDirectory $base -WindowStyle Hidden
}

# 2) web console on 7860
if (-not (Test-Port 7860)) {
    Start-Process -FilePath $py `
        -ArgumentList "web.py" `
        -WorkingDirectory $base -WindowStyle Hidden
}

# 3) wait for the console, up to 20 seconds
for ($i = 0; $i -lt 40; $i++) {
    if (Test-Port 7860) { break }
    Start-Sleep -Milliseconds 500
}

Start-Process $url
