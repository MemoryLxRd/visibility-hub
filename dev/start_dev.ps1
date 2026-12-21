$ErrorActionPreference = "Stop"

$DevDir = $PSScriptRoot
$RepoRoot = Split-Path -Parent $DevDir

$PromExe = Join-Path $DevDir "bin\prometheus\prometheus.exe"
$PromCfg = Join-Path $DevDir "prometheus.dev.yml"
$PromData = Join-Path $DevDir "data\prometheus"

$GrafHome = Join-Path $DevDir "bin\grafana"
$GrafExe = Join-Path $GrafHome "bin\grafana-server.exe"
$GrafProv = Join-Path $RepoRoot "server\grafana\provisioning"
$GrafData = Join-Path $DevDir "data\grafana"
$GrafLogs = Join-Path $GrafData "logs"

$MockScript = Join-Path $DevDir "mock_exporter.py"

if (-not (Test-Path $PromExe)) {
    throw "Prometheus binary not found: $PromExe"
}
if (-not (Test-Path $GrafExe)) {
    throw "Grafana binary not found: $GrafExe"
}

New-Item -ItemType Directory -Force -Path $PromData, $GrafData, $GrafLogs | Out-Null

# Locate real Python executable (skip WindowsApps Store stub)
$PythonExe = $null
$pyCmd = Get-Command python -ErrorAction SilentlyContinue
if ($pyCmd -and $pyCmd.Source -notlike "*\Microsoft\WindowsApps\*") {
    $PythonExe = $pyCmd.Source
}
if (-not $PythonExe) {
    $PythonExe = Get-ChildItem -Path "$env:LOCALAPPDATA\Programs\Python\Python*\python.exe", "C:\Python*\python.exe" -ErrorAction SilentlyContinue |
        Sort-Object FullName -Descending |
        Select-Object -First 1 -ExpandProperty FullName
}
if (-not $PythonExe) {
    throw "Python executable not found."
}

Write-Host "Starting Mock Exporter (127.0.0.1:9100)..."
Start-Process -FilePath "powershell.exe" -ArgumentList @(
    "-NoExit",
    "-Command",
    "`$host.UI.RawUI.WindowTitle = 'Visibility Hub - Mock Exporter (9100)'; & '$PythonExe' '$MockScript'"
) -WorkingDirectory $DevDir

Write-Host "Starting Prometheus (127.0.0.1:9090)..."
Start-Process -FilePath "powershell.exe" -ArgumentList @(
    "-NoExit",
    "-Command",
    "`$host.UI.RawUI.WindowTitle = 'Visibility Hub - Prometheus (9090)'; & '$PromExe' --config.file='$PromCfg' --storage.tsdb.path='$PromData' --web.listen-address='127.0.0.1:9090' --web.enable-lifecycle"
) -WorkingDirectory $DevDir

Write-Host "Starting Grafana (127.0.0.1:3000)..."
$grafCmd = @"
`$host.UI.RawUI.WindowTitle = 'Visibility Hub - Grafana (3000)'
`$env:GF_DEFAULT_LANGUAGE = 'ru-RU'
`$env:GF_SECURITY_ADMIN_USER = 'admin'
`$env:GF_SECURITY_ADMIN_PASSWORD = 'admin'
`$env:GF_SERVER_HTTP_ADDR = '127.0.0.1'
`$env:GF_SERVER_HTTP_PORT = '3000'
`$env:GF_PATHS_PROVISIONING = '$GrafProv'
`$env:GF_PATHS_DATA = '$GrafData'
`$env:GF_PATHS_LOGS = '$GrafLogs'
& '$GrafExe' -homepath '$GrafHome'
"@
Start-Process -FilePath "powershell.exe" -ArgumentList @(
    "-NoExit",
    "-Command",
    $grafCmd
) -WorkingDirectory $GrafHome

Write-Host "Starting Control Panel (127.0.0.1:8080)..."
$cpCmd = @"
`$host.UI.RawUI.WindowTitle = 'Visibility Hub - Control Panel (8080)'
`$env:DEV_MODE = 'true'
`$env:CONTROL_PANEL_HOST = '127.0.0.1'
`$env:CONTROL_PANEL_PORT = '8080'
& '$PythonExe' -m uvicorn server.control_panel.main:app --host 127.0.0.1 --port 8080
"@
Start-Process -FilePath "powershell.exe" -ArgumentList @(
    "-NoExit",
    "-Command",
    $cpCmd
) -WorkingDirectory $RepoRoot

Write-Host "Starting Telegram Bot Webhook (127.0.0.1:8081)..."
$botCmd = @"
`$host.UI.RawUI.WindowTitle = 'Visibility Hub - Telegram Bot (8081)'
`$env:PROMETHEUS_URL = 'http://127.0.0.1:9090'
`$env:BOT_WEBHOOK_HOST = '127.0.0.1'
`$env:BOT_WEBHOOK_PORT = '8081'
& '$PythonExe' -m uvicorn server.telegram_bot.main:app --host 127.0.0.1 --port 8081
"@
Start-Process -FilePath "powershell.exe" -ArgumentList @(
    "-NoExit",
    "-Command",
    $botCmd
) -WorkingDirectory $RepoRoot

Write-Host ""
Write-Host "Dev environment launched:"
Write-Host "  Mock Exporter : http://127.0.0.1:9100/metrics"
Write-Host "  Prometheus    : http://127.0.0.1:9090"
Write-Host "  Grafana       : http://127.0.0.1:3000 (admin / admin)"
Write-Host "  Control Panel : http://127.0.0.1:8080"
Write-Host "  Telegram Bot  : http://127.0.0.1:8081"
