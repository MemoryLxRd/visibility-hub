[Unit]
Description=Visibility Hub Prometheus
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${VHUB_USER}
Group=${VHUB_GROUP}
MemoryMax=260M
ExecStart=${PROMETHEUS_BIN} \
  --config.file=${INSTALL_DIR}/server/prometheus/prometheus.yml \
  --storage.tsdb.path=${INSTALL_DIR}/data/prometheus \
  --storage.tsdb.retention.time=7d \
  --web.listen-address=127.0.0.1:${PROMETHEUS_PORT} \
  --web.enable-lifecycle
ExecReload=/bin/kill -HUP $MAINPID
Restart=on-failure
RestartSec=5s

[Install]
WantedBy=multi-user.target
