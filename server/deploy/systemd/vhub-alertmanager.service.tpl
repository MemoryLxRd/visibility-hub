[Unit]
Description=Visibility Hub Alertmanager
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${VHUB_USER}
Group=${VHUB_GROUP}
MemoryMax=90M
ExecStart=${ALERTMANAGER_BIN} \
  --config.file=${INSTALL_DIR}/server/deploy/rendered/alertmanager.yml \
  --storage.path=${INSTALL_DIR}/data/alertmanager \
  --web.listen-address=127.0.0.1:${ALERTMANAGER_PORT}
ExecReload=/bin/kill -HUP $MAINPID
Restart=on-failure
RestartSec=5s

[Install]
WantedBy=multi-user.target
