# PROJECT_CONTEXT.md — Контекст проекта Visibility Hub

Актуально для активного linked worktree `implement_deployment_wizard` (поверх базового коммита `f6e9eb0` ветки `main`).

---

## 1. Назначение и архитектура

**Visibility Hub** — система мониторинга и безопасного управления инфраструктурой (Production-Safe Deployment), разворачиваемая поверх действующих продакшн-VDS в `/opt/visibility-hub/` без вмешательства в существующие сервисы.

### Текущая топология (основной узел)
- **Основной VDS (`<PRIMARY_VDS>`):** 2 GB RAM, 1 vCPU, swap 2 GB.
- **VPN-интерфейс:** `amn0` (AmneziaWG), внутренний адрес `<VPN_IP>/24`.
- **Безопасность Telegram-бота:** строго **Read-Only** (только доставка алертов Alertmanager и чтение статуса; команды/кнопки перезапуска служб, редактирования конфигов и shell-выполнения запрещены).
- **Control Panel (FastAPI):** изолированная веб-панель с авторизацией по `X-API-Token` (`CONTROL_PANEL_TOKEN`) и декларативным белым списком действий (`ALLOWED_ACTIONS`, без `shell=True`).
- **Мониторинг в Grafana и Telegram:**
  - карточки бэкапов БД на дашборде Grafana намеренно оставлены с `No data` до подключения отдельного проекта бэкапов;
  - отдельная плитка VPN (`amn0`) на дашборд Grafana не добавляется — `amn0` отслеживается через `node_network_up{device="amn0"}` и команду `/status` в Telegram-боте.
- **Второй сервер (Worker VDS) и межнодовые туннели:** перенесены в **дальний бэклог** (`ROADMAP.md`); в v1 мастер работает по модели «один запуск = один сервер».

---

## 2. Стек технологий

- **Python 3** (боевое окружение `/opt/visibility-hub/venv`), `FastAPI`, `Uvicorn`, `Pydantic` (`pydantic-settings`), `httpx`, `aiogram` v3
- **Локальный мастер развёртывания (`wizard/`):** `Python 3`, `paramiko`, `rich`, `httpx`, `python-dotenv`, `PyInstaller`
- **Мониторинг и алертинг:** `Prometheus` (v3.2.1 / v3+), `Alertmanager` (v0.28.0), `Grafana`, `node_exporter`
- **Сеть и проксирование:** `Caddy` (только отдельный сниппет без перезаписи основного конфига), `AmneziaWG` (`amn0`)

---

## 3. Актуальные порты на `<PRIMARY_VDS>`

| Компонент | Привязка | Примечание |
|---|---|---|
| Control Panel (`vhub-control-panel`) | `<VPN_IP>:8085` | Только VPN-интерфейс, никогда `0.0.0.0` |
| Telegram Bot Webhook (`vhub-telegram-bot`) | `127.0.0.1:8086` | Локальный приём `/webhook/alerts` от Alertmanager |
| Prometheus (`vhub-prometheus`) | `127.0.0.1:9091` | Self-scrape + TSDB (`retention=7d`) |
| Alertmanager (`vhub-alertmanager`) | `127.0.0.1:9095` | Локальная маршрутизация алертов |
| Node Exporter (`vhub-node-exporter`) | `127.0.0.1:9100` | Метрики ОС, `systemd` и `amn0` (`MemoryMax=50M`) |
| Grafana (`grafana-server`) | `*:3000` | Проксируется через сниппет Caddy |

> **Занятые внешние/системные порты (не трогать):** `:443`, `:8080`, `:8081`.

---

## 4. Структура `server/deploy/` и лимиты ресурсов

Все шаблоны и скрипты развёртывания находятся в `server/deploy/`:

- `server/deploy/bootstrap_vds.sh` — идемпотентная первичная подготовка VDS (пользователь `visibility-hub`, директории `/opt/visibility-hub/{data/prometheus,data/alertmanager,logs}`, пакеты APT, бинарники Prometheus/Alertmanager, Grafana APT с отключённым автостартом, `/opt/visibility-hub/venv`).
- `server/deploy/install_visibility_hub.sh` — скрипт-мастер развёртывания (поддерживает `--dry-run` и `--apply`, автоопределение VPN IP, подбор свободных портов через `ss -tlnH`, сохранение существующих секретов `.env`, рендер через `envsubst`).
- `server/deploy/prometheus.yml.tpl` — шаблон конфигурации Prometheus (`${PROMETHEUS_PORT}`, `${ALERTMANAGER_PORT}`, `rule_files` из `/opt/visibility-hub/server/prometheus/rules/*.yml`).
- `server/deploy/alertmanager.yml.tpl` — шаблон маршрутизации алертов в `http://${BOT_WEBHOOK_HOST}:${BOT_WEBHOOK_PORT}/webhook/alerts` (`send_resolved: true`).
- `server/deploy/Caddyfile.snippet.tpl` — отдельный сниппет обратного прокси для Grafana на `127.0.0.1:${GRAFANA_PORT}`.
- `server/deploy/systemd/`:
  - `vhub-prometheus.service.tpl` (`MemoryMax=260M`)
  - `vhub-alertmanager.service.tpl` (`MemoryMax=90M`)
  - `vhub-control-panel.service.tpl` (`MemoryMax=120M`)
  - `vhub-telegram-bot.service.tpl` (`MemoryMax=200M`)
  - `grafana-limits.conf.tpl` (`MemoryMax=350M`)

Системный пользователь/группа: `visibility-hub:visibility-hub`.

---

## 5. Локальный мастер развёртывания (`wizard/`, Этап 7)

Локальный CLI/TUI-мастер разворачивает и диагностирует серверы с рабочей машины администратора по SSH/SFTP без необходимости держать Git или Deploy Keys на целевом VDS.

### Структура `wizard/`
- `wizard/__init__.py` — метаданные пакета мастера.
- `wizard/main.py` — точка входа CLI (`--silent`, `--config`, `--mode master|status|uninstall`, `--confirm-remove`, `--lang ru|en`), упрощённое меню v1 («один запуск = один сервер»: `1. Установить / обновить Visibility Hub`, `2. Диагностика (Dry-Run / Status)`, `3. Удалить сервис наблюдения (Uninstall)`, `4. Выход`), явный запрос целевого хоста, быстрый вход по SSH (двойной Enter с автоподстановкой `~/.ssh/id_ed25519` / `~/.ssh/id_rsa`), повтор ввода при `SSHAuthError` (до 3 попыток) и пауза перед возвратом в меню.
- `wizard/demo_main.py` — автономный **Demo Mode** (`[DEMO]`) без SSH/SFTP, Telegram-запросов и записи на диск (`wizard.env` / `wizard_run.log`) для снятия скриншотов и демонстрации интерфейса.
- `wizard/ui.py` — единое окно фаз `PhaseTracker` на базе `rich.live.Live` + `rich.table.Table` (`PENDING` → `RUNNING` со спиннером и таймером → `OK` / `FAILED` / `SKIPPED`, вывод 1–2 последних непустых строк `stdout`/`stderr`), потоковый логгер `RunLogger` (пишет `wizard_run.log` с маскированием секретов `***`) и итоговые сводки.
- `wizard/ssh_client.py` — SSH/SFTP-транспорт на `paramiko` (ключи Ed25519/RSA/ECDSA с passphrase, пароль, кастомный порт, проверка `id -u` и автоматическое оборачивание системных команд в `sudo`, потоковое чтение `run_stream`, загрузка директорий `upload_directory` с пропуском `__pycache__`, `*.log`, `*.pyc`, `targets/nodes/*.json`, локального `.env`, нормализацией CRLF → LF и правами `0755` для `.sh`).
- `wizard/config.py`, `wizard/i18n.py`, `wizard/paths.py` — модель конфигурации `WizardConfig`, строгая Pre-Flight валидация `validate_config`, загрузка словарей `locales/ru.json` / `locales/en.json` без хардкода текстов в Python и разрешение путей ресурсов для запуска из исходников и PyInstaller `--onefile`.
- `wizard/wizard.env.example`, `wizard/requirements.txt`, `wizard/build_exe.bat`, `wizard/build_demo_exe.bat` — шаблон Silent Mode с подсказками, список зависимостей и скрипты сборки переносимых `wizard/dist/visibility-hub-wizard.exe` и `wizard/dist/visibility-hub-wizard-demo.exe`.
- `wizard/steps/`:
  - `preflight.py` — чтение `/etc/os-release`, `uname -m`, `/proc/meminfo` (предупреждение при свободном RAM < 500 МБ), `ip -4 -o addr show` (`amn0`/`wg0`/`tun0`/`tailscale0` с fallback на `127.0.0.1`), `ss -tlnH`, прикладных `systemd`-юнитов (отсекая системный шум и `vhub-*`), чтение `${INSTALL_DIR}/.env` с сохранением портов при обновлении.
  - `telegram_check.py` — прямая проверка `TELEGRAM_BOT_TOKEN` и `TELEGRAM_ALLOWED_CHAT_IDS` через `httpx` (`POST .../sendMessage`) до записи на сервер.
  - `common.py` — установка официального бинарника `node_exporter` (при отсутствии) и ожидание `active` у `systemd`-служб.
  - `master.py` — полный 7-фазный пайплайн Master Node (SSH → Pre-Flight → тест Telegram → SFTP-загрузка `server/`, `locales/`, `.env.example` → `bootstrap_vds.sh` + `node_exporter` → `install_visibility_hub.sh --apply` → проверка `active` у 6 служб и вывод сводки).
  - `worker.py` — сохранён в репозитории для бэклога (подключение `Worker VDS` / межнодовых туннелей), убран из активного меню v1.
  - `status.py` — режим Dry-Run / Status (только чтение: RAM/swap, порты, VPN и статус 6 служб без записи на диск).
  - `uninstall.py` — безопасное удаление строго сервисов Visibility Hub (`vhub-*`, `/usr/local/bin/node_exporter`, `grafana-server.service.d/limits.conf`, `${INSTALL_DIR}`, пользователь `visibility-hub`; Grafana — только по явному `[y/N]`, защита вводом `REMOVE` / `--confirm-remove`; Caddy, Docker, `containerd`, AmneziaWG/Xray и прикладные службы не затрагиваются).

### Режимы работы v1 («один запуск = один сервер»)
- **Interactive Mode** (`visibility-hub-wizard.exe`): меню из 4 пунктов с обязательным запросом целевого сервера и паузой `Enter` перед возвратом в меню.
- **Silent Mode** (`--silent --config wizard/wizard.env --mode master|status|uninstall`): автоматический запуск со строгой Pre-Flight валидацией до первой записи на сервер (для удаления требуется `--confirm-remove`).
- **Demo Mode** (`visibility-hub-wizard-demo.exe`): безопасная симуляция с заглушками и переключателем `RU / EN` для скриншотов и портфолио.

### Статус проверки и сборки
- Синтаксис всех `.py`-файлов в `wizard/` и `wizard/steps/` проверен через `python -m py_compile`.
- Словари `locales/ru.json` и `locales/en.json` синхронизированы (без хардкода пользовательских строк в Python).
- Подтверждено отсутствие `shell=True`, `eval`, `exec` и привязки сервисов к `0.0.0.0` (только обнаруженный VPN-интерфейс или fallback `127.0.0.1`).
- Переносимый [wizard/dist/visibility-hub-wizard.exe](wizard/dist/visibility-hub-wizard.exe) собран через `wizard/build_exe.bat` (рядом доступен автономный [wizard/dist/visibility-hub-wizard-demo.exe](wizard/dist/visibility-hub-wizard-demo.exe) для скриншотов).

---

## 6. Переменные `.env` (шаблон без секретов)

```dotenv
DEFAULT_LANG=ru
VPN_INTERFACE=amn0
VPN_IP=<VPN_IPV4>
GRAFANA_ADMIN_USER=admin
GRAFANA_ADMIN_PASSWORD=<CHANGE_ME>
GRAFANA_PORT=3000
TELEGRAM_BOT_TOKEN=<TELEGRAM_BOT_TOKEN>
TELEGRAM_ADMIN_ID=<TELEGRAM_ADMIN_ID>
TELEGRAM_ALLOWED_CHAT_IDS=<COMMA_SEPARATED_CHAT_IDS>
PROMETHEUS_URL=http://127.0.0.1:<PROMETHEUS_PORT>
PROMETHEUS_PORT=9090
ALERTMANAGER_PORT=9093
NODE_EXPORTER_PORT=9100
BOT_WEBHOOK_HOST=127.0.0.1
BOT_WEBHOOK_PORT=8081
BOT_LANG=ru
CONTROL_PANEL_HOST=<VPN_IPV4>
CONTROL_PANEL_PORT=8080
CONTROL_PANEL_TOKEN=<GENERATED_HEX_24>
APP_SERVICE_NAME=app.service
DEV_MODE=false
```

---

## 7. Жёсткие правила (`AI_RULES.md`)

1. **Zero-Regression:** не менять работающие модули и сигнатуры без прямого запроса; вносить минимальный точечный дифф.
2. **Production-Safe Deployment:** не перезапускать `docker` (`systemctl restart docker`), не сбрасывать фаервол (`ufw reset`), не перезаписывать основной `/etc/caddy/Caddyfile` и конфиги Nginx; все файлы серверной части размещать в `/opt/visibility-hub/`.
3. **Сетевая привязка:** не биндить сервисы на `0.0.0.0` (использовать `127.0.0.1` или `${VPN_IP}`).
4. **Безопасность Telegram vs Control Panel:** бот строго Read-Only; Control Panel исполняет только белый список команд с `shell=False`.
5. **Локализация и динамическая конфигурация:** пользовательские строки выносятся в `locales/ru.json` и `locales/en.json`; запрещён хардкод IP, портов, имён серверов и VPN-интерфейсов в коде и шаблонах.
6. **Локальное тестирование:** сохранять работоспособность `dev/` (`mock_exporter.py`).

---

## 8. Git Worktree

- **Main worktree:** `visibility-hub` (ветка `main`).
- **Активный Linked worktree:** `implement_deployment_wizard` (ветка `implement_deployment_wizard`) — содержит реализацию Этапа 7 (`wizard/` и обновлённые словари `locales/`) перед слиянием в `main` через PR.

---

## 9. Дальний бэклог (Out of Scope для v1)

- Мультисерверная топология **Master — Worker** (`wizard/steps/worker.py`, подключение `Worker VDS` и `<SECONDARY_APP>` через межнодовые VPN-туннели `amn0`).
- Модуль мониторинга бэкапов БД (`server/prometheus/rules/backup_alerts.yml` и карточка бэкапов на дашборде Grafana).
