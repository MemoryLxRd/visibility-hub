[Unit]
Description=Visibility Hub Read-Only Telegram Bot & Alertmanager Webhook
After=network-online.target vhub-prometheus.service
Wants=network-online.target

[Service]
Type=simple
User=${VHUB_USER}
Group=${VHUB_GROUP}
WorkingDirectory=${INSTALL_DIR}
EnvironmentFile=${INSTALL_DIR}/.env
MemoryMax=200M
ExecStart=${INSTALL_DIR}/venv/bin/uvicorn server.telegram_bot.main:app --host ${BOT_WEBHOOK_HOST} --port ${BOT_WEBHOOK_PORT}
Restart=on-failure
RestartSec=5s

[Install]
WantedBy=multi-user.target
