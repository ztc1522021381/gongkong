# 工业智能体初级 - 一键启动
# 没在跑的模型代理（18080）和控制台（7860）会被拉起来，然后打开浏览器；已经在跑的就复用。
#
# 重要：这个文件必须保存成 UTF-8 **带 BOM**。Windows PowerShell 5 没有 BOM 时会按 ANSI 读，
# 下面的中文会把字符串引号吃掉，脚本解析失败 —— 而且窗口是隐藏的，双击后什么反应都没有。

$ErrorActionPreference = "Continue"
$base = Split-Path -Parent $MyInvocation.MyCommand.Path
$py   = Join-Path $base ".venv\Scripts\python.exe"
$url  = "http://127.0.0.1:7860/"
$log  = Join-Path $base "out\launch.log"

function Test-Port([int]$p) {
    try {
        $c = New-Object Net.Sockets.TcpClient
        $c.Connect("127.0.0.1", $p)
        $c.Close()
        return $true
    } catch { return $false }
}

function Fail([string]$msg) {
    $dir = Split-Path -Parent $log
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    Add-Content -Path $log -Value ("[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $msg) -Encoding UTF8
    Add-Type -AssemblyName System.Windows.Forms
    [System.Windows.Forms.MessageBox]::Show($msg + "`n`n日志：" + $log, "工业智能体初级", "OK", "Error") | Out-Null
    exit 1
}

if (-not (Test-Path $py)) {
    Fail ("Python 虚拟环境没找到：`n" + $py + "`n`n请先在项目目录运行 setup.bat。")
}

if (-not (Test-Port 18080)) {
    Start-Process -FilePath $py -ArgumentList "proxy.py","--dsh","--port","18080" `
        -WorkingDirectory $base -WindowStyle Hidden
}

if (-not (Test-Port 7860)) {
    Start-Process -FilePath $py -ArgumentList "web.py" -WorkingDirectory $base -WindowStyle Hidden
}

for ($i = 0; $i -lt 40; $i++) {
    if (Test-Port 7860) { break }
    Start-Sleep -Milliseconds 500
}

if (-not (Test-Port 7860)) {
    Fail "控制台没起来：127.0.0.1:7860 没有监听。请在项目目录手动运行 .venv\Scripts\python.exe web.py 看报错。"
}

Start-Process $url
