**English** | [Русский](README.ru.md)

# Visibility Hub

**Visibility Hub** is an all-in-one monitoring and isolated management system for Linux VDS (`<PRIMARY_VDS>`) designed for **Production-Safe Deployment**. It deploys alongside existing workloads inside `/opt/visibility-hub/` with strict separation of security contours: a **Read-Only Telegram bot** for alerts and status inspection, and a **VPN-only FastAPI Control Panel** for whitelisted service operations.

### Key Highlights
- **Zero-Disruption Deployment:** installs strictly inside `/opt/visibility-hub/` under a dedicated `visibility-hub` system user without restarting Docker (`systemctl restart docker`), resetting firewall rules (`ufw reset`), or overwriting existing Caddy/Nginx configurations.
- **Automatic Service Discovery:** dynamically discovers running application `systemd` units (such as `app.service`) and free ports during installation without hardcoding IPs, server names, or unit lists.
- **Portable Local Deployment Wizard:** deploys, upgrades, inspects (Dry-Run / Status), and cleanly uninstalls from an administrator workstation over SSH/SFTP without storing Git credentials or Deploy Keys on `<PRIMARY_VDS>`.
- **Bilingual Localization (RU / EN):** all UI strings, bot messages, wizard prompts, and Grafana dashboards are synchronized through `locales/en.json` and `locales/ru.json`.

---

## Architecture & Security

Visibility Hub enforces a strict boundary between observation and control:

### 1. Separated Security Contours
- **Read-Only Contour (Telegram Bot + Prometheus + Alertmanager + Grafana):**
  - `vhub-telegram-bot` is strictly **Read-Only**: it delivers Alertmanager alerts and serves status checks only. Service restart commands, configuration edits, and shell execution are architecturally prohibited.
  - `vhub-prometheus`, `vhub-alertmanager`, `vhub-node-exporter`, and the bot webhook (`vhub-telegram-bot`) bind strictly to `127.0.0.1` — never `0.0.0.0`.
- **Isolated Write Contour (VPN-Only FastAPI Control Panel):**
  - `vhub-control-panel` binds exclusively to the internal VPN interface (`<VPN_IP>`) — never `0.0.0.0`.
  - All privileged endpoints require the `X-API-Token` header verified via constant-time comparison (`secrets.compare_digest`), with Swagger/ReDoc disabled (`docs_url=None`, `redoc_url=None`).
  - Only declaratively whitelisted actions (`ALLOWED_ACTIONS`, e.g. restarting `app.service` or reading `journalctl` logs for allowed units) can be executed via `subprocess.run(..., shell=False)` with a per-action cooldown and audit logging (`logs/control_audit.log`).

### 2. Resource Isolation (`MemoryMax` Limits)
Every `systemd` unit is capped with hard `MemoryMax` limits to prevent OOM Killer interference with primary production workloads on `<PRIMARY_VDS>`:

| Service Unit | Network Bind | Resource Limit | Role |
|---|---|---|---|
| `vhub-prometheus` | `127.0.0.1:${PROMETHEUS_PORT}` | `MemoryMax=260M` | Metrics scraping & TSDB (`retention=7d`, `file_sd_configs`) |
| `vhub-alertmanager` | `127.0.0.1:${ALERTMANAGER_PORT}` | `MemoryMax=90M` | Alert deduplication & webhook routing |
| `vhub-control-panel` | `<VPN_IP>:${CONTROL_PANEL_PORT}` | `MemoryMax=120M` | VPN-only FastAPI panel (`X-API-Token`, `shell=False`) |
| `vhub-telegram-bot` | `127.0.0.1:${BOT_WEBHOOK_PORT}` | `MemoryMax=200M` | Read-Only Telegram bot & Alertmanager webhook |
| `vhub-node-exporter` | `127.0.0.1:${NODE_EXPORTER_PORT}` | `MemoryMax=50M` | Host, `systemd` (`app.service`), and VPN interface metrics |
| `grafana-server` | Isolated Caddy snippet (`127.0.0.1:${GRAFANA_PORT}`) | `MemoryMax=350M` | Pre-provisioned RU/EN dashboards (via `limits.conf` drop-in) |

---

## Screenshots

Captured in offline **Demo Mode** (`[DEMO]`, no SSH connections, Telegram requests, or disk writes).

### Main Menu
![Visibility Hub Wizard — Menu](docs/screenshots/1_EN.png)

### Deployment Summary
![Visibility Hub Wizard — Deployment Summary](docs/screenshots/2_EN.png)

### Diagnostics (Dry-Run / Status)
![Visibility Hub Wizard — Diagnostics](docs/screenshots/3_EN.png)

### Grafana Dashboard (EN)
![Visibility Hub Grafana Dashboard — Monitoring & Control](docs/screenshots/dashboard_en.png)

*Grafana dashboard captured in kiosk mode using the local dev sandbox (`dev/mock_exporter.py`).*

---

## Quick Start

### Option 1: Download Prebuilt Wizard (`v1.0.0`)

1. Download `visibility-hub-wizard.exe` from the [Visibility Hub v1.0.0 Release](https://github.com/MemoryLxRd/visibility-hub/releases/tag/v1.0.0).
2. Verify the SHA-256 checksum in PowerShell before running:

```powershell
Get-FileHash -Path .\visibility-hub-wizard.exe -Algorithm SHA256
```

Expected SHA-256:

```text
AA209065D4524CE659A3496BE1BAB287F664B0B40FF4DE0E12259F8E0361C201
```

3. Run in **Interactive Mode** and follow the prompts for `<PRIMARY_VDS>`:

```powershell
.\visibility-hub-wizard.exe
```

Or run in **Silent Mode** using a local config copied from `wizard/wizard.env.example` (never commit `.env` files):

```powershell
.\visibility-hub-wizard.exe --silent --config wizard\wizard.env --mode master
```

### Option 2: Build from Source (`wizard/build_exe.bat`)

Requirements: Windows with Python 3.10+.

```powershell
python -m pip install -r wizard\requirements.txt
wizard\build_exe.bat
```

The portable executable is created at `wizard\dist\visibility-hub-wizard.exe`. Compute its checksum:

```powershell
Get-FileHash -Path wizard\dist\visibility-hub-wizard.exe -Algorithm SHA256
```

### Local Development Sandbox

To test the Control Panel, dashboards, and alerts locally without connecting to `<PRIMARY_VDS>`, use the local mock stack in `dev/` (`mock_exporter.py` + `dev/docker-compose.dev.yml` or `dev/run_dev.bat`).

---

## Project Structure

```text
visibility-hub/
├── server/                 # Server-side components deployed to /opt/visibility-hub/
│   ├── control_panel/      # VPN-only FastAPI Control Panel (X-API-Token, ALLOWED_ACTIONS, shell=False)
│   ├── telegram_bot/       # Read-Only Telegram bot (aiogram v3) & Alertmanager webhook
│   ├── deploy/             # bootstrap_vds.sh, install_visibility_hub.sh, Caddy/Prometheus/systemd templates
│   ├── grafana/            # Provisioned datasources and synchronized RU/EN dashboards
│   └── prometheus/         # Alert rules and dynamic file_sd_configs targets
├── wizard/                 # Local SSH/SFTP Deployment Wizard (Interactive, Silent & Demo modes)
│   ├── steps/              # Pre-Flight inspection, Telegram check, Master deploy, Status, Uninstall
│   ├── build_exe.bat       # PyInstaller --onefile build script for visibility-hub-wizard.exe
│   └── wizard.env.example  # Sanitized Silent Mode configuration template
├── locales/                # Synchronized RU/EN dictionaries (en.json, ru.json)
├── dev/                    # Local dev sandbox (docker-compose.dev.yml, mock_exporter.py, start/stop scripts)
├── docs/screenshots/       # Offline Demo Mode screenshots (EN / RU)
├── AI_RULES.md             # Engineering & production-safety rules
└── LICENSE                 # MIT License
```

---

## License

This project is licensed under the **MIT License** — see the [LICENSE](LICENSE) file for details.
