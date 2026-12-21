$ErrorActionPreference = "SilentlyContinue"

Write-Host "Stopping Visibility Hub dev services..."

# Stop Prometheus and Grafana binaries
Get-Process -Name "prometheus", "grafana-server" | Stop-Process -Force

# Stop Python running mock_exporter.py, Control Panel, or Telegram Bot (uvicorn)
Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
    Where-Object {
        $_.CommandLine -like "*mock_exporter.py*" -or
        $_.CommandLine -like "*server.control_panel.main:app*" -or
        $_.CommandLine -like "*server.telegram_bot.main:app*"
    } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

# Close PowerShell windows spawned by start_dev.ps1
Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe'" |
    Where-Object { $_.CommandLine -like "*Visibility Hub - *" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

Write-Host "All dev services stopped."
