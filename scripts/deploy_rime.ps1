<#
.SYNOPSIS
    一键部署 流韵 (RimeFlow) 到 Windows 小狼毫 (Rime Weasel) + 雾凇大词库 (rime-ice)。
#>

param(
    [switch]$InstallWeasel,
    [switch]$SkipRimeIce
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$SourceRimeDir = Join-Path $ProjectRoot "rime"
$TargetRimeDir = Join-Path $env:APPDATA "Rime"

function Find-WeaselDeployer {
    foreach ($base in @((Join-Path $env:ProgramFiles "Rime"), (Join-Path ${env:ProgramFiles(x86)} "Rime"))) {
        if (Test-Path $base) {
            $found = Get-ChildItem -Path $base -Filter "WeaselDeployer.exe" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($found) { return $found.FullName }
        }
    }
    return $null
}

Write-Host "=== 流韵 (RimeFlow) 一键部署到小狼毫 + 雾凇大词库 ===" -ForegroundColor Cyan

$deployer = Find-WeaselDeployer
if (-not $deployer) {
    if ($InstallWeasel) {
        Write-Host "[1/4] 正在通过 winget 安装小狼毫 (Rime.Weasel)..." -ForegroundColor Yellow
        winget install --id Rime.Weasel --exact --accept-package-agreements --accept-source-agreements
        $deployer = Find-WeaselDeployer
    } else {
        Write-Host "[提示] 未检测到小狼毫，可加 -InstallWeasel 自动安装。" -ForegroundColor Yellow
    }
} else {
    Write-Host "[1/4] 已检测到小狼毫：$deployer" -ForegroundColor Green
}

if (-not (Test-Path $TargetRimeDir)) {
    New-Item -ItemType Directory -Path $TargetRimeDir -Force | Out-Null
}

if ((-not $SkipRimeIce) -and (-not (Test-Path (Join-Path $TargetRimeDir "double_pinyin.schema.yaml")))) {
    Write-Host "[2/4] 正在拉取雾凇拼音全量大词库 (iDvel/rime-ice)..." -ForegroundColor Yellow
    $tmp = Join-Path $env:TEMP ("rime-ice-" + [guid]::NewGuid().ToString("N"))
    git clone --depth 1 https://github.com/iDvel/rime-ice.git $tmp
    if ($LASTEXITCODE -ne 0) { throw "克隆 rime-ice 失败，请检查网络后重试。" }
    Get-ChildItem -Path $tmp -Force | Where-Object { $_.Name -ne ".git" } | ForEach-Object {
        Copy-Item -Path $_.FullName -Destination (Join-Path $TargetRimeDir $_.Name) -Recurse -Force
    }
    Remove-Item -Path $tmp -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host "[2/4] 雾凇大词库已就绪。" -ForegroundColor Green
} else {
    Write-Host "[2/4] 检测到已有雾凇自然码方案，保留现有词库。" -ForegroundColor Green
}

Write-Host "[3/4] 正在部署 流韵 (RimeFlow) 配置与 Lua 插件..." -ForegroundColor Yellow
$FlowDataDir = Join-Path $env:USERPROFILE ".zrm-flow"
if (-not (Test-Path $FlowDataDir)) { New-Item -ItemType Directory -Path $FlowDataDir -Force | Out-Null }
$sourceDict = Join-Path $TargetRimeDir "cn_dicts\base.dict.yaml"
if ((Test-Path -LiteralPath $sourceDict) -and (Get-Command python -ErrorAction SilentlyContinue)) {
    $compiler = Join-Path $PSScriptRoot "build_lexicon.py"
    & python -B -X utf8 $compiler --dict $sourceDict --output (Join-Path $FlowDataDir "lexicon")
    if ($LASTEXITCODE -ne 0) { Write-Warning "词典索引生成失败，继续使用内置样例及原生候选。" }
} else {
    Write-Warning "未找到公开基础词表或 Python，暂用内置样例及原生候选。"
}
$customFiles = @("default.custom.yaml", "double_pinyin.custom.yaml", "weasel.custom.yaml")
$backupDir = Join-Path $TargetRimeDir ("backup_zrm_flow_" + (Get-Date -Format "yyyyMMdd_HHmmss"))
$hasOld = $false
foreach ($f in $customFiles) { if (Test-Path (Join-Path $TargetRimeDir $f)) { $hasOld = $true } }
if ($hasOld) {
    New-Item -ItemType Directory -Path $backupDir -Force | Out-Null
    foreach ($f in $customFiles) {
        $p = Join-Path $TargetRimeDir $f
        if (Test-Path $p) { Copy-Item $p (Join-Path $backupDir $f) -Force }
    }
}
foreach ($f in $customFiles) {
    Copy-Item (Join-Path $SourceRimeDir $f) (Join-Path $TargetRimeDir $f) -Force
}
Get-ChildItem -Path $SourceRimeDir -Filter "*.ico" -ErrorAction SilentlyContinue | ForEach-Object {
    Copy-Item $_.FullName (Join-Path $TargetRimeDir $_.Name) -Force
}
$luaDst = Join-Path $TargetRimeDir "lua"
if (-not (Test-Path $luaDst)) { New-Item -ItemType Directory -Path $luaDst -Force | Out-Null }
Copy-Item (Join-Path $SourceRimeDir "lua\*") $luaDst -Recurse -Force
Write-Host "[3/4] 已写入 $TargetRimeDir" -ForegroundColor Green

if ($deployer) {
    Write-Host "[4/4] 正在触发小狼毫重新部署..." -ForegroundColor Yellow
    Start-Process -FilePath $deployer -ArgumentList "/deploy" -Wait
    Write-Host "[4/4] 部署完成！按 F4 或 Ctrl+` 确认方案为「流韵双拼」。" -ForegroundColor Green
} else {
    Write-Host "[4/4] 配置已写入，安装小狼毫后点击重新部署即可生效。" -ForegroundColor Yellow
}
