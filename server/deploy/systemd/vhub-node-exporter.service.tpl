[Unit]
Description=Visibility Hub Node Exporter
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${VHUB_USER}
Group=${VHUB_GROUP}
MemoryMax=50M
ExecStart=/usr/local/bin/node_exporter --web.listen-address=127.0.0.1:${NODE_EXPORTER_PORT} ${NODE_EXPORTER_SYSTEMD_ARGS}
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
