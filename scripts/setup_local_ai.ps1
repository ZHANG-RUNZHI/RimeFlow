<#
.SYNOPSIS
    一键安装本地 Ollama 并拉取轻量中文模型（默认 qwen2.5:0.5b，仅 ~450MB 显存或 0 显存 CPU 模式）。
#>

param(
    [string]$Model = "qwen2.5:0.5b"
)

$ErrorActionPreference = "Stop"

function Find-Ollama {
    $c = Get-Command ollama -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    $p = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
    if (Test-Path $p) { return $p }
    return $null
}

Write-Host "=== 配置 流韵 (RimeFlow) 本地模型：Ollama + $Model ===" -ForegroundColor Cyan

$exe = Find-Ollama
if (-not $exe) {
    Write-Host "[1/3] 正在通过 winget 安装 Ollama..." -ForegroundColor Yellow
    winget install --id Ollama.Ollama --exact --accept-package-agreements --accept-source-agreements
    $exe = Find-Ollama
    if (-not $exe) { throw "未找到 ollama.exe，请重开终端后再运行本脚本。" }
} else {
    Write-Host "[1/3] 已检测到 Ollama：$exe" -ForegroundColor Green
}

$up = $false
try { $null = Invoke-RestMethod "http://127.0.0.1:11434/api/tags" -TimeoutSec 2; $up = $true } catch {}
if (-not $up) {
    Start-Process -FilePath $exe -ArgumentList "serve" -WindowStyle Hidden
    Start-Sleep -Seconds 3
}

Write-Host "[2/3] 正在拉取 $Model ..." -ForegroundColor Yellow
& $exe pull $Model

Write-Host "[3/3] 正在执行单步 Top-K Logprobs 预热测速..." -ForegroundColor Yellow
$sw = [System.Diagnostics.Stopwatch]::StartNew()
$body = @{
    model = $Model
    prompt = "今天外面下雨了，不想"
    raw = $true
    stream = $false
    logprobs = $true
    top_logprobs = 10
    keep_alive = "5m"
    options = @{ num_ctx = 512; num_predict = 1; temperature = 0.0 }
} | ConvertTo-Json -Depth 5 -Compress
$resp = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/generate" -Method Post -ContentType "application/json; charset=utf-8" -Body ([System.Text.Encoding]::UTF8.GetBytes($body))
$sw.Stop()
$topTokens = @()
if ($resp.logprobs -and $resp.logprobs.Count -gt 0 -and $resp.logprobs[0].top_logprobs) {
    $topTokens = ($resp.logprobs[0].top_logprobs | Select-Object -First 6 | ForEach-Object { $_.token })
}
Write-Host "      Top-K 预测：$($topTokens -join ', ')" -ForegroundColor Green
Write-Host "      耗时：$($sw.ElapsedMilliseconds) ms" -ForegroundColor Green
