[Unit]
Description=Visibility Hub Control Panel (FastAPI)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${VHUB_USER}
Group=${VHUB_GROUP}
WorkingDirectory=${INSTALL_DIR}
EnvironmentFile=${INSTALL_DIR}/.env
MemoryMax=120M
ExecStart=${INSTALL_DIR}/venv/bin/uvicorn server.control_panel.main:app --host ${CONTROL_PANEL_HOST} --port ${CONTROL_PANEL_PORT}
Restart=on-failure
RestartSec=5s

[Install]
WantedBy=multi-user.target
