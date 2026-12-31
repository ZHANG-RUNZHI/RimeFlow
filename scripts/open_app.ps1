<#
.SYNOPSIS
    以独立无边框桌面窗口打开 流韵 (RimeFlow)（利用系统内置 Edge App 模式，免 Electron 体积，关闭窗口后台仍静默服务 Rime）。
#>

param(
    [int]$Port = 18928
)

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$AppScript = Join-Path $ProjectRoot "core\app.py"
$Url = "http://127.0.0.1:$Port"

function Test-DaemonAlive {
    try {
        $null = Invoke-RestMethod -Uri "$Url/api/health" -TimeoutSec 1
        return $true
    } catch {
        return $false
    }
}

if (-not (Test-DaemonAlive)) {
    Write-Host "正在静默拉起 流韵 (RimeFlow) 常驻后台服务..." -ForegroundColor Cyan
    $pyw = Get-Command pythonw -ErrorAction SilentlyContinue
    $exe = if ($pyw) { $pyw.Source } else { (Get-Command python).Source }
    Start-Process -FilePath $exe -ArgumentList @("`"$AppScript`"", "--port", "$Port") -WindowStyle Hidden
    for ($i = 0; $i -lt 15; $i++) {
        Start-Sleep -Milliseconds 250
        if (Test-DaemonAlive) { break }
    }
}

$edgeCandidates = @(
    "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
    "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe"
)
$edge = $edgeCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1

if ($edge) {
    $profileDir = Join-Path $env:LOCALAPPDATA "zrm-flow\edge-app-profile"
    Start-Process -FilePath $edge -ArgumentList @(
        "--app=$Url",
        "--user-data-dir=`"$profileDir`"",
        "--window-size=1260,840"
    )
    Write-Host "已打开 流韵 (RimeFlow) 独立桌面窗口 ($Url)。关闭窗口后后台守护进程会继续服务输入法。" -ForegroundColor Green
} else {
    Start-Process $Url
}
