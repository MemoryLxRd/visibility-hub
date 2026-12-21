# ROADMAP.md — План разработки Visibility Hub

- [x] **Этап 1.** Базовая архитектура, регламент `AI_RULES.md`, структура репозитория и локальный dev-стенд (`dev/`, `mock_exporter.py`).
- [x] **Этап 2.** Локализация (`locales/ru.json`, `locales/en.json`) и дашборды Grafana (`server/grafana/provisioning/`).
- [x] **Этап 3.** Правила алертинга Prometheus (`server/prometheus/rules/infrastructure_alerts.yml`, `backup_alerts.yml`).
- [x] **Этап 4.** Изолированная Control Panel на FastAPI (`server/control_panel/`) с белым списком действий и аудит-логом.
- [x] **Этап 5.** Read-Only Telegram-бот и Alertmanager webhook (`server/telegram_bot/`).
- [x] **Этап 6.** Production-Safe Deployment (`server/deploy/`: `bootstrap_vds.sh`, `install_visibility_hub.sh`, шаблоны конфигов и `systemd`-юнитов):
  - все 6 служб работают на `<PRIMARY_VDS>` (`8085`, `8086`, `9091`, `9095`, `9100`, `3000`);
  - в Grafana исправлены «Светофор служб» (`state="active"`, 6 зелёных плиток) и график CPU (`node_cpu_seconds_total`);
  - в Control Panel выведена переменная `APP_SERVICE_NAME=app.service` и выдана группа `systemd-journal`.
- [x] **Этап 7.** Релизный `.exe`-мастер установки, диагностики и безопасного удаления (`wizard/` v1):
  - локальный SFTP-оркестратор поверх `server/deploy/` (без Git и Deploy Keys на целевом VDS);
  - модель v1 «один запуск = один сервер» (меню из 4 пунктов: `1. Установить / обновить Visibility Hub`, `2. Диагностика (Dry-Run / Status)`, `3. Удалить сервис наблюдения (Uninstall)`, `4. Выход`, обязательный запрос целевого хоста перед каждым действием);
  - быстрый вход по SSH-ключу через двойной `Enter` (`~/.ssh/id_ed25519` / `~/.ssh/id_rsa`), повторный ввод пароля/ключа при `AuthenticationException` (до 3 попыток), пауза `Enter` перед возвратом в меню;
  - безопасный модуль удаления `wizard/steps/uninstall.py` (строго службы `vhub-*`, `/usr/local/bin/node_exporter`, `${INSTALL_DIR}` и пользователь `visibility-hub`, подтверждение `REMOVE` / `--confirm-remove`, без влияния на Caddy, Docker, `containerd` и VPN);
  - живое окно фаз `PhaseTracker` (`rich.live`), `RunLogger` (`wizard_run.log` с маскированием секретов), синхронные словари `locales/ru.json` и `locales/en.json`;
  - сборка `wizard/dist/visibility-hub-wizard.exe` и отдельного безопасного демо-файла `wizard/dist/visibility-hub-wizard-demo.exe`.
- [ ] **Этап 8.** Слияние в `main` и подготовка к портфолио:
  - Pull Request из активного worktree `implement_deployment_wizard` в `main`;
  - оформление `README.md` со скриншотами работы мастера и дашбордов;
  - проверка истории Git на отсутствие секретов и приватных данных перед публикацией.

---

## Дальний бэклог (Out of Scope для v1)

- Мультисерверная топология **Master — Worker** (`wizard/steps/worker.py`, подключение `Worker VDS` и `<SECONDARY_APP>` через межнодовые VPN-туннели `amn0`).
- Модуль мониторинга бэкапов БД (`server/prometheus/rules/backup_alerts.yml` и соответствующая карточка дашборда Grafana).

---

## Текущий статус и следующий шаг

- **Текущий статус:** Этап 7 (`wizard/` v1 + `demo_main.py`) завершён и собран в активном linked worktree `implement_deployment_wizard` (ветка `implement_deployment_wizard`).
- **Следующий шаг:** перейти к Этапу 8 — проверить историю Git, слить PR из `implement_deployment_wizard` в `main` и оформить `README.md` со скриншотами.
