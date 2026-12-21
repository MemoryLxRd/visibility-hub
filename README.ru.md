[English](README.md) | **Русский**

# Visibility Hub

**Visibility Hub** — комплексная система мониторинга и изолированного управления Linux VDS (`<PRIMARY_VDS>`), спроектированная по принципу **Production-Safe Deployment**. Система разворачивается поверх действующих серверов внутри `/opt/visibility-hub/` со строгим разделением контуров безопасности: **Read-Only Telegram-бот** отвечает за алерты и чтение статуса, а **VPN-only Control Panel на FastAPI** — за выполнение разрешённых административных действий.

### Ключевые возможности
- **Безопасное развёртывание поверх продакшна:** все серверные файлы изолированы в `/opt/visibility-hub/` под отдельным системным пользователем `visibility-hub` без перезапуска Docker (`systemctl restart docker`), сброса фаервола (`ufw reset`) и перезаписи основных конфигов Caddy / Nginx.
- **Автообнаружение служб и портов:** мастер автоматически находит запущенные прикладные `systemd`-юниты (например, `app.service`) и свободные порты без хардкода IP-адресов, имён серверов и списков сервисов.
- **Переносимый локальный мастер развёртывания:** установка, обновление, диагностика (Dry-Run / Status) и безопасное удаление выполняются с рабочей машины по SSH/SFTP без хранения Git и Deploy Keys на `<PRIMARY_VDS>`.
- **Двуязычная локализация (RU / EN):** все строки интерфейса, сообщений бота, мастера и дашбордов Grafana синхронизированы через словари `locales/ru.json` и `locales/en.json`.

---

## Архитектура и безопасность

Visibility Hub жёстко разделяет контуры наблюдения и управления:

### 1. Разделение контуров безопасности
- **Контур Read-Only (Telegram-бот + Prometheus + Alertmanager + Grafana):**
  - `vhub-telegram-bot` работает строго в режиме **Read-Only**: доставляет уведомления Alertmanager и отображает статус инфраструктуры. Кнопки и команды перезапуска служб, редактирования конфигов или запуска shell-команд архитектурно запрещены.
  - `vhub-prometheus`, `vhub-alertmanager`, `vhub-node-exporter` и webhook Telegram-бота (`vhub-telegram-bot`) привязаны исключительно к `127.0.0.1` и никогда не слушают `0.0.0.0`.
- **Изолированный контур Write (VPN-only Control Panel на FastAPI):**
  - `vhub-control-panel` привязан исключительно к внутреннему IP VPN-интерфейса (`<VPN_IP>`) — никогда к `0.0.0.0`.
  - Все защищённые эндпоинты требуют заголовок `X-API-Token` с проверкой в постоянном времени (`secrets.compare_digest`), а публичная документация Swagger/ReDoc отключена (`docs_url=None`, `redoc_url=None`).
  - Разрешено выполнение только декларативного белого списка действий (`ALLOWED_ACTIONS`, например, перезапуск `app.service` или чтение логов `journalctl` для разрешённых юнитов) строго через `subprocess.run(..., shell=False)` с защитой cooldown и журналом аудита (`logs/control_audit.log`).

### 2. Изоляция ресурсов (лимиты `MemoryMax`)
Для каждого `systemd`-юнита задан жёсткий предел `MemoryMax`, чтобы исключить срабатывание OOM Killer против основных рабочих сервисов на `<PRIMARY_VDS>`:

| Юнит `systemd` | Сетевая привязка | Лимит памяти | Назначение |
|---|---|---|---|
| `vhub-prometheus` | `127.0.0.1:${PROMETHEUS_PORT}` | `MemoryMax=260M` | Сбор метрик и TSDB (`retention=7d`, `file_sd_configs`) |
| `vhub-alertmanager` | `127.0.0.1:${ALERTMANAGER_PORT}` | `MemoryMax=90M` | Дедупликация и маршрутизация алертов |
| `vhub-control-panel` | `<VPN_IP>:${CONTROL_PANEL_PORT}` | `MemoryMax=120M` | VPN-only панель FastAPI (`X-API-Token`, `shell=False`) |
| `vhub-telegram-bot` | `127.0.0.1:${BOT_WEBHOOK_PORT}` | `MemoryMax=200M` | Read-Only Telegram-бот и webhook Alertmanager |
| `vhub-node-exporter` | `127.0.0.1:${NODE_EXPORTER_PORT}` | `MemoryMax=50M` | Метрики ОС, `systemd` (`app.service`) и VPN-интерфейса |
| `grafana-server` | Отдельный сниппет Caddy (`127.0.0.1:${GRAFANA_PORT}`) | `MemoryMax=350M` | Преднастроенные RU/EN дашборды (drop-in `limits.conf`) |

---

## Скриншоты

Сняты в автономном **Demo Mode** (`[DEMO]`, без подключений по SSH, запросов к Telegram и записи файлов на диск).

### Главное меню
![Мастер Visibility Hub — Меню](docs/screenshots/1_RU.png)

### Итоги развёртывания
![Мастер Visibility Hub — Итоги развёртывания](docs/screenshots/2_RU.png)

### Диагностика (Dry-Run / Status)
![Мастер Visibility Hub — Диагностика](docs/screenshots/3_RU.png)

### Дашборд Grafana (RU)
![Дашборд Grafana Visibility Hub — Мониторинг и управление](docs/screenshots/dashboard_ru.png)

*Дашборд Grafana снят в режиме kiosk на локальном dev-стенде (`dev/mock_exporter.py`).*

---

## Быстрый старт

### Вариант 1: Скачать готовый мастер (`v1.0.0`)

1. Скачайте `visibility-hub-wizard.exe` со страницы релиза [Visibility Hub v1.0.0](https://github.com/MemoryLxRd/visibility-hub/releases/tag/v1.0.0).
2. Перед запуском проверьте контрольную сумму SHA-256 в PowerShell:

```powershell
Get-FileHash -Path .\visibility-hub-wizard.exe -Algorithm SHA256
```

Ожидаемый SHA-256:

```text
AA209065D4524CE659A3496BE1BAB287F664B0B40FF4DE0E12259F8E0361C201
```

3. Запустите **интерактивный режим** и укажите параметры подключения к `<PRIMARY_VDS>`:

```powershell
.\visibility-hub-wizard.exe
```

Либо запустите **Silent Mode** с локальным конфигом на основе `wizard/wizard.env.example` (не добавляйте `.env` в Git):

```powershell
.\visibility-hub-wizard.exe --silent --config wizard\wizard.env --mode master
```

### Вариант 2: Сборка из исходников (`wizard/build_exe.bat`)

Требования: Windows и Python 3.10+.

```powershell
python -m pip install -r wizard\requirements.txt
wizard\build_exe.bat
```

Переносимый исполняемый файл будет собран в `wizard\dist\visibility-hub-wizard.exe`. Проверка SHA-256:

```powershell
Get-FileHash -Path wizard\dist\visibility-hub-wizard.exe -Algorithm SHA256
```

### Локальный dev-стенд

Для локальной проверки Control Panel, дашбордов и алертов без подключения к `<PRIMARY_VDS>` используйте песочницу в `dev/` (`mock_exporter.py` + `dev/docker-compose.dev.yml` или `dev/run_dev.bat`).

---

## Структура проекта

```text
visibility-hub/
├── server/                 # Серверная часть, разворачиваемая в /opt/visibility-hub/
│   ├── control_panel/      # VPN-only веб-панель FastAPI (X-API-Token, ALLOWED_ACTIONS, shell=False)
│   ├── telegram_bot/       # Read-Only Telegram-бот (aiogram v3) и webhook Alertmanager
│   ├── deploy/             # bootstrap_vds.sh, install_visibility_hub.sh, шаблоны Caddy/Prometheus/systemd
│   ├── grafana/            # Провижининг источников данных и синхронизированных RU/EN дашбордов
│   └── prometheus/         # Правила алертов и динамические цели file_sd_configs
├── wizard/                 # Локальный мастер развёртывания по SSH/SFTP (Interactive, Silent и Demo)
│   ├── steps/              # Pre-Flight проверка, тест Telegram, установка Master, Status, Uninstall
│   ├── build_exe.bat       # Сборка переносимого visibility-hub-wizard.exe (PyInstaller --onefile)
│   └── wizard.env.example  # Шаблон конфигурации Silent Mode без секретов
├── locales/                # Синхронизированные словари RU/EN (ru.json, en.json)
├── dev/                    # Локальный стенд разработки (docker-compose.dev.yml, mock_exporter.py, скрипты)
├── docs/screenshots/       # Демо-скриншоты интерфейса (EN / RU)
├── AI_RULES.md             # Инженерный регламент и правила безопасности
└── LICENSE                 # Лицензия MIT
```

---

## Лицензия

Проект распространяется под лицензией **MIT License** — подробности в файле [LICENSE](LICENSE).
