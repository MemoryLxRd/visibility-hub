# Drop-in override for Grafana systemd unit (/etc/systemd/system/grafana-server.service.d/limits.conf)
[Service]
MemoryMax=350M
Environment="GF_PATHS_PROVISIONING=${INSTALL_DIR}/server/grafana/provisioning"
Environment="GF_DEFAULT_LANGUAGE=${GF_DEFAULT_LANGUAGE}"
Environment="GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH=${INSTALL_DIR}/server/grafana/provisioning/dashboards/${LANG_LOWER}/visibility_hub_${LANG_LOWER}.json"
