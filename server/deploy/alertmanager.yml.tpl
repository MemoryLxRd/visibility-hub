global:
  resolve_timeout: 5m

route:
  group_by: ['alertname', 'instance', 'severity']
  group_wait: 15s
  group_interval: 2m
  repeat_interval: 4h
  receiver: 'visibility-hub-telegram'

receivers:
  - name: 'visibility-hub-telegram'
    webhook_configs:
      - url: 'http://${BOT_WEBHOOK_HOST}:${BOT_WEBHOOK_PORT}/webhook/alerts'
        send_resolved: true
