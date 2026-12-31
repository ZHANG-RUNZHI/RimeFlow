<#
.SYNOPSIS
    一键开启或关闭 流韵 (RimeFlow) 后台常驻进程的 Windows 开机自启。
#>

param(
    [switch]$Enable,
    [switch]$Disable,
    [int]$Port = 18928
)

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$AppScript = Join-Path $ProjectRoot "core\app.py"
$StartupDir = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup"
$ShortcutPath = Join-Path $StartupDir "zrm-flow-daemon.lnk"

if ($Disable) {
    if (Test-Path $ShortcutPath) {
        Remove-Item $ShortcutPath -Force
        Write-Host "已关闭 流韵 (RimeFlow) 开机自启。" -ForegroundColor Yellow
    } else {
        Write-Host "当前未开启开机自启。" -ForegroundColor DarkGray
    }
    exit 0
}

if ($Enable -or (-not $Disable)) {
    $pyw = Get-Command pythonw -ErrorAction SilentlyContinue
    $exe = if ($pyw) { $pyw.Source } else { (Get-Command python).Source }
    $wsh = New-Object -ComObject WScript.Shell
    $sc = $wsh.CreateShortcut($ShortcutPath)
    $sc.TargetPath = $exe
    $sc.Arguments = "`"$AppScript`" --port $Port"
    $sc.WorkingDirectory = $ProjectRoot
    $sc.WindowStyle = 7
    $sc.Description = "RimeFlow (流韵) Dual-AI Rime Companion Daemon"
    $sc.Save()
    Write-Host "已开启开机静默常驻自启：$ShortcutPath" -ForegroundColor Green
}
