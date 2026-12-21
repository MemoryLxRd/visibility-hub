global:
  scrape_interval: 15s
  evaluation_interval: 15s

alerting:
  alertmanagers:
    - static_configs:
        - targets: ["127.0.0.1:${ALERTMANAGER_PORT}"]

rule_files:
  - "${INSTALL_DIR}/server/prometheus/rules/*.yml"

scrape_configs:
  - job_name: "prometheus"
    static_configs:
      - targets: ["127.0.0.1:${PROMETHEUS_PORT}"]

  - job_name: "node_exporter"
    static_configs:
      - targets: ["127.0.0.1:${NODE_EXPORTER_PORT}"]
