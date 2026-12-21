param(
    [string]$GrafanaUrl = "http://127.0.0.1:3000",
    [string]$GrafanaUser = "admin",
    [string]$GrafanaPassword = "admin"
)

$ErrorActionPreference = "Stop"

$BaseUrl = $GrafanaUrl.TrimEnd("/")
$HealthUrl = "$BaseUrl/api/health"
$SearchUrl = "$BaseUrl/api/search?type=dash-db"

# 1. Check that local Grafana is responding
try {
    $null = Invoke-RestMethod -Uri $HealthUrl -Method Get -TimeoutSec 5
} catch {
    Write-Host "Локальная Grafana не отвечает на $BaseUrl." -ForegroundColor Red
    Write-Host "Сначала запустите dev/run_dev.bat" -ForegroundColor Yellow
    exit 1
}

# 2. Fetch dashboards from Grafana API (try anonymous first, then Basic Auth)
$Dashboards = $null
try {
    $Dashboards = Invoke-RestMethod -Uri $SearchUrl -Method Get -TimeoutSec 10
} catch {
    $statusCode = $null
    if ($_.Exception.Response -and $_.Exception.Response.StatusCode) {
        $statusCode = [int]$_.Exception.Response.StatusCode
    }
    if ($statusCode -eq 401 -or $statusCode -eq 403) {
        $authBytes = [System.Text.Encoding]::ASCII.GetBytes("${GrafanaUser}:${GrafanaPassword}")
        $authHeader = @{
            Authorization = "Basic " + [Convert]::ToBase64String($authBytes)
        }
        try {
            $Dashboards = Invoke-RestMethod -Uri $SearchUrl -Method Get -Headers $authHeader -TimeoutSec 10
        } catch {
            Write-Host "Не удалось получить список дашбордов через $SearchUrl (проверьте логин/пароль Grafana)." -ForegroundColor Red
            Write-Host "Ошибка: $($_.Exception.Message)" -ForegroundColor Red
            exit 1
        }
    } else {
        Write-Host "Не удалось обратиться к Grafana API: $SearchUrl" -ForegroundColor Red
        Write-Host "Ошибка: $($_.Exception.Message)" -ForegroundColor Red
        exit 1
    }
}

if (-not $Dashboards -or $Dashboards.Count -eq 0) {
    Write-Host "В Grafana не найдено ни одного дашборда ($SearchUrl вернул пустой список)." -ForegroundColor Red
    exit 1
}

# Helper to find dashboard by exact title, UID, or fallback pattern
function Find-Dashboard {
    param(
        [array]$List,
        [string[]]$ExactTitles,
        [string[]]$PreferredUids,
        [string]$TitlePattern
    )
    foreach ($title in $ExactTitles) {
        $hit = $List | Where-Object { $_.title -eq $title } | Select-Object -First 1
        if ($hit) { return $hit }
    }
    foreach ($uid in $PreferredUids) {
        $hit = $List | Where-Object { $_.uid -eq $uid } | Select-Object -First 1
        if ($hit) { return $hit }
    }
    if ($TitlePattern) {
        $hit = $List | Where-Object { $_.title -match $TitlePattern } | Select-Object -First 1
        if ($hit) { return $hit }
    }
    return $null
}

$ruDash = Find-Dashboard -List $Dashboards `
    -ExactTitles @("Visibility Hub (RU)", "Visibility Hub — Мониторинг и управление") `
    -PreferredUids @("visibility-hub-ru") `
    -TitlePattern "Visibility Hub.*(RU|Мониторинг)"

$enDash = Find-Dashboard -List $Dashboards `
    -ExactTitles @("Visibility Hub (EN)", "Visibility Hub — Monitoring & Control") `
    -PreferredUids @("visibility-hub-en") `
    -TitlePattern "Visibility Hub.*(EN|Monitoring)"

if (-not $ruDash -or -not $enDash) {
    Write-Host "Не удалось найти оба дашборда (RU и EN) в Grafana." -ForegroundColor Red
    Write-Host "Найденные дашборды:" -ForegroundColor Yellow
    $Dashboards | ForEach-Object { Write-Host "  - $($_.title) (uid: $($_.uid))" }
    exit 1
}

function Build-KioskUrl {
    param([object]$Dashboard)
    if ($Dashboard.url) {
        return "$BaseUrl$($Dashboard.url)?kiosk"
    }
    return "$BaseUrl/d/$($Dashboard.uid)?kiosk"
}

$ruUrl = Build-KioskUrl -Dashboard $ruDash
$enUrl = Build-KioskUrl -Dashboard $enDash

# 3. Open both dashboards in default browser in kiosk mode
Write-Host "Найдены дашборды:" -ForegroundColor Green
Write-Host "  [RU] $($ruDash.title) (uid: $($ruDash.uid))"
Write-Host "       $ruUrl"
Write-Host "  [EN] $($enDash.title) (uid: $($enDash.uid))"
Write-Host "       $enUrl"
Write-Host ""
Write-Host "Открываю обе вкладки в браузере по умолчанию..." -ForegroundColor Cyan

Start-Process $ruUrl
Start-Process $enUrl

# 4. Print screenshot naming hint
$RepoRoot = Split-Path -Parent $PSScriptRoot
$ScreenshotsDir = Join-Path $RepoRoot "docs\screenshots"

Write-Host ""
Write-Host "Подсказка по сохранению скриншотов:" -ForegroundColor Yellow
Write-Host "  Если браузер запросит вход, используйте: $GrafanaUser / $GrafanaPassword"
Write-Host "  Сохраните скриншоты в папку: $ScreenshotsDir"
Write-Host "    - RU-дашборд -> docs\screenshots\dashboard_ru.png"
Write-Host "    - EN-дашборд -> docs\screenshots\dashboard_en.png"
