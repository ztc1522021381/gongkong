# 工业智能体初级 - 首次安装脚本（Windows）
# 作用：建虚拟环境 -> 装依赖 -> 补齐 PLC 引擎 -> 生成 .env -> 跑一次离线自检
# 用法：右键“使用 PowerShell 运行”，或在终端里执行  powershell -ExecutionPolicy Bypass -File setup.ps1

$ErrorActionPreference = "Stop"
$base = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $base

Write-Host "==> 1/5 检查 Python" -ForegroundColor Cyan
$cands = @(
    (Join-Path $base ".venv\Scripts\python.exe"),
    "py",
    "python"
)
$pyExe = $null
$pyArgs = @()
if (Test-Path $cands[0]) {
    $pyExe = $cands[0]
} else {
    foreach ($c in @("py", "python")) {
        $cmd = Get-Command $c -ErrorAction SilentlyContinue
        if ($cmd) {
            $ver = & $c -c "import sys;print(sys.version_info[:2])" 2>$null
            if ($ver -match "3\.(1[0-9])") { $pyExe = $c; break }
        }
    }
}
if (-not $pyExe) {
    Write-Host "没找到 Python 3.10+。请先安装 https://www.python.org/downloads/ 并勾选 Add to PATH。" -ForegroundColor Red
    exit 1
}
& $pyExe -c "import sys;print('Python', sys.version.split()[0])"

Write-Host "==> 2/5 建虚拟环境 .venv" -ForegroundColor Cyan
if (-not (Test-Path (Join-Path $base ".venv\Scripts\python.exe"))) {
    & $pyExe -m venv .venv
} else {
    Write-Host "    已存在，跳过"
}
$venvPy = Join-Path $base ".venv\Scripts\python.exe"

Write-Host "==> 3/5 安装依赖" -ForegroundColor Cyan
& $venvPy -m pip install --upgrade pip
& $venvPy -m pip install -r requirements.txt

Write-Host "==> 4/5 补齐 PLC 引擎" -ForegroundColor Cyan
$binExe = Join-Path $base "bin\plc.exe"
$engExe = Join-Path $base "dsh-plugin\engine\plc.exe"
if (Test-Path $binExe) {
    if (-not (Test-Path $engExe)) {
        New-Item -ItemType Directory -Force -Path (Split-Path $engExe) | Out-Null
        Copy-Item $binExe $engExe
        Write-Host "    已把 bin\plc.exe 复制到 dsh-plugin\engine\"
    } else {
        Write-Host "    dsh-plugin\engine\plc.exe 已存在，跳过"
    }
} else {
    Write-Host "    ! 找不到 bin\plc.exe，PLC 编译器缺失，只能看界面不能真编译。" -ForegroundColor Yellow
}

Write-Host "==> 5/5 生成 .env 并自检" -ForegroundColor Cyan
$envFile = Join-Path $base ".env"
if (-not (Test-Path $envFile)) {
    Copy-Item (Join-Path $base ".env.example") $envFile
    Write-Host "    已生成 .env —— 如果用 DeepSeek 官方接口，请把 DEEPSEEK_API_KEY 填上；" -ForegroundColor Yellow
    Write-Host "    如果本机开着 DSH（DeepSeek Harness），不填也能用，直接走 DSH 已登录的模型。" -ForegroundColor Yellow
}
& $venvPy cli.py --selftest

Write-Host ""
Write-Host "完成。双击 launch.vbs（或桌面快捷方式）即可打开界面： http://127.0.0.1:7860/" -ForegroundColor Green
