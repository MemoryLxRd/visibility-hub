# Visibility Hub — Grafana reverse proxy snippet
# Include this snippet in /etc/caddy/Caddyfile (e.g. import /etc/caddy/snippets/visibility-hub-grafana.caddy).
# Never overwrite the main /etc/caddy/Caddyfile.

${GRAFANA_CADDY_ADDRESS} {
    reverse_proxy 127.0.0.1:${GRAFANA_PORT}
}
