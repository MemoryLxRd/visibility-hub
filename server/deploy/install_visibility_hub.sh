#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Visibility Hub — Production-Safe Deployment Master Script
# Does NOT restart docker, does NOT run ufw reset, and does NOT touch /etc/caddy/Caddyfile.

set -euo pipefail

DRY_RUN=false
APPLY=false

usage() {
  cat <<'EOF'
Usage: install_visibility_hub.sh [--dry-run | --apply] [--help]

Options:
  --dry-run   Run diagnostics only (VPN detection, port probing, template check) without writing to disk.
  --apply     Render configs and apply systemd units + alertmanager.yml, then reload and enable services (requires root).
  -h, --help  Show this help message and exit.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      DRY_RUN=true
      shift
      ;;
    --apply)
      APPLY=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "[ERROR] Unknown argument: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

if [[ "${DRY_RUN}" == "true" ]] && [[ "${APPLY}" == "true" ]]; then
  echo "[ERROR] --dry-run and --apply cannot be used together." >&2
  exit 1
fi

if [[ "${APPLY}" == "true" ]] && [[ "${EUID}" -ne 0 ]]; then
  echo "[ERROR] --apply requires root privileges (EUID=0)." >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
INSTALL_DIR="${INSTALL_DIR:-/opt/visibility-hub}"
RENDERED_DIR="${SCRIPT_DIR}/rendered"
ENV_FILE="${ENV_FILE:-${INSTALL_DIR}/.env}"

echo "=== Visibility Hub Deployment Master ==="
if [[ "${DRY_RUN}" == "true" ]]; then
  echo "Mode: DRY-RUN (no disk writes)"
elif [[ "${APPLY}" == "true" ]]; then
  echo "Mode: APPLY (render + install systemd units & enable services)"
else
  echo "Mode: RENDER (write .env and rendered configs only)"
fi
echo "Install dir: ${INSTALL_DIR}"
echo ""

# ---------------------------------------------------------------------------
# 1. Detect VPN interface and IPv4 address (amn0 -> wg0 -> tailscale0)
# ---------------------------------------------------------------------------
detect_vpn_interface() {
  local candidates=()
  if [[ -n "${VPN_INTERFACE:-}" ]]; then
    candidates+=("${VPN_INTERFACE}")
  fi
  candidates+=("amn0" "wg0" "tailscale0")

  local iface ipv4
  for iface in "${candidates[@]}"; do
    if command -v ip >/dev/null 2>&1; then
      ipv4="$(ip -4 -o addr show dev "${iface}" 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -n1 || true)"
      if [[ -n "${ipv4}" ]]; then
        VPN_INTERFACE="${iface}"
        VPN_IP="${VPN_IP:-${ipv4}}"
        return 0
      fi
    fi
  done
  return 1
}

VPN_DETECTED=false
if [[ -n "${VPN_IP:-}" ]]; then
  VPN_INTERFACE="${VPN_INTERFACE:-amn0}"
  VPN_DETECTED=true
elif detect_vpn_interface; then
  VPN_DETECTED=true
fi

if [[ "${VPN_DETECTED}" == "true" ]]; then
  echo "[OK] VPN interface: ${VPN_INTERFACE} (IPv4: ${VPN_IP})"
else
  if [[ "${DRY_RUN}" == "true" ]]; then
    VPN_INTERFACE="${VPN_INTERFACE:-amn0}"
    VPN_IP="127.0.0.1"
    echo "[WARN] No active VPN interface (amn0, wg0, tailscale0) detected; using 127.0.0.1 for dry-run diagnostics."
  else
    echo "[ERROR] No active VPN interface (amn0, wg0, tailscale0) found and VPN_IP is not set." >&2
    echo "        Refusing to bind services to 0.0.0.0. Set VPN_INTERFACE / VPN_IP and retry." >&2
    exit 1
  fi
fi

# ---------------------------------------------------------------------------
# 2. Check port availability via ss -tlnH and allocate free ports
# ---------------------------------------------------------------------------
ALLOCATED_PORTS=()
SS_AVAILABLE=false
LISTENING_PORTS=""

if command -v ss >/dev/null 2>&1; then
  SS_AVAILABLE=true
  LISTENING_PORTS="$(ss -tlnH 2>/dev/null | awk '{print $4}' | awk -F: '{print $NF}' | sort -u || true)"
else
  echo "[WARN] 'ss' command not found; skipping live socket checks."
fi

is_port_busy() {
  local port="$1"
  local p
  for p in "${ALLOCATED_PORTS[@]:-}"; do
    if [[ "${p}" == "${port}" ]]; then
      return 0
    fi
  done
  if [[ "${SS_AVAILABLE}" == "true" ]] && [[ -n "${LISTENING_PORTS}" ]]; then
    if echo "${LISTENING_PORTS}" | grep -qx "${port}"; then
      return 0
    fi
  fi
  return 1
}

pick_free_port() {
  local var_name="$1"
  local default_port="$2"
  local candidate="${!var_name:-${default_port}}"

  while is_port_busy "${candidate}"; do
    candidate=$((candidate + 1))
  done

  ALLOCATED_PORTS+=("${candidate}")
  printf -v "${var_name}" '%s' "${candidate}"
  export "${var_name}"

  if [[ "${candidate}" == "${default_port}" ]]; then
    echo "  [OK]         ${var_name}=${candidate} (default)"
  else
    echo "  [REASSIGNED] ${var_name}=${candidate} (default ${default_port} was busy)"
  fi
}

echo ""
echo "Port allocation report (via ss -tlnH):"
pick_free_port CONTROL_PANEL_PORT 8080
pick_free_port BOT_WEBHOOK_PORT 8081
pick_free_port PROMETHEUS_PORT 9090
pick_free_port ALERTMANAGER_PORT 9093
pick_free_port GRAFANA_PORT 3000
pick_free_port NODE_EXPORTER_PORT 9100

# ---------------------------------------------------------------------------
# 3. Prepare environment variables for .env and envsubst
# ---------------------------------------------------------------------------
read_env_value() {
  local file="$1"
  local key="$2"
  local line val
  line="$(grep -E "^[[:space:]]*(export[[:space:]]+)?${key}=" "${file}" | tail -n1 || true)"
  if [[ -z "${line}" ]]; then
    return 0
  fi
  val="${line#*=}"
  val="${val%$'\r'}"
  val="${val#"${val%%[![:space:]]*}"}"
  val="${val%"${val##*[![:space:]]}"}"
  if [[ ( "${val}" == \"*\" && "${val}" == *\" ) || ( "${val}" == \'*\' && "${val}" == *\' ) ]]; then
    val="${val:1:${#val}-2}"
  fi
  printf '%s' "${val}"
}

if [[ -f "${ENV_FILE}" ]]; then
  echo ""
  echo "[INFO] Found existing ${ENV_FILE}; preserving configured secrets..."
  for key in DEFAULT_LANG TELEGRAM_BOT_TOKEN TELEGRAM_ALLOWED_CHAT_IDS BOT_LANG CONTROL_PANEL_TOKEN MONITORED_SERVICES; do
    if [[ -z "${!key:-}" ]]; then
      existing_val="$(read_env_value "${ENV_FILE}" "${key}")"
      if [[ -n "${existing_val}" ]]; then
        printf -v "${key}" '%s' "${existing_val}"
      fi
    fi
  done
fi

export DEV_MODE="false"
export DEFAULT_LANG="${DEFAULT_LANG:-ru}"
export BOT_LANG="${BOT_LANG:-${DEFAULT_LANG}}"
if [[ "${DEFAULT_LANG,,}" == "en"* ]]; then
  LANG_LOWER="en"
  GF_DEFAULT_LANGUAGE="en-US"
else
  LANG_LOWER="ru"
  GF_DEFAULT_LANGUAGE="ru-RU"
fi
export LANG_LOWER GF_DEFAULT_LANGUAGE
export VPN_INTERFACE
export VPN_IP
export INSTALL_DIR
export VHUB_USER="${VHUB_USER:-visibility-hub}"
export VHUB_GROUP="${VHUB_GROUP:-visibility-hub}"
export PROMETHEUS_BIN="${PROMETHEUS_BIN:-/usr/local/bin/prometheus}"
export ALERTMANAGER_BIN="${ALERTMANAGER_BIN:-/usr/local/bin/alertmanager}"

export CONTROL_PANEL_HOST="${CONTROL_PANEL_HOST:-${VPN_IP}}"
if [[ "${CONTROL_PANEL_HOST}" == "0.0.0.0" ]]; then
  echo "[ERROR] CONTROL_PANEL_HOST must never be 0.0.0.0." >&2
  exit 1
fi

export BOT_WEBHOOK_HOST="${BOT_WEBHOOK_HOST:-127.0.0.1}"
export PROMETHEUS_URL="http://127.0.0.1:${PROMETHEUS_PORT}"
export GRAFANA_CADDY_ADDRESS="${GRAFANA_CADDY_ADDRESS:-http://${VPN_IP}}"

export GRAFANA_ADMIN_USER="${GRAFANA_ADMIN_USER:-admin}"
export GRAFANA_ADMIN_PASSWORD="${GRAFANA_ADMIN_PASSWORD:-change_me_strong_password}"
export TELEGRAM_BOT_TOKEN="${TELEGRAM_BOT_TOKEN:-your_bot_token_here}"
export TELEGRAM_ADMIN_ID="${TELEGRAM_ADMIN_ID:-123456789}"
export TELEGRAM_ALLOWED_CHAT_IDS="${TELEGRAM_ALLOWED_CHAT_IDS:-123456789}"

if [[ -z "${CONTROL_PANEL_TOKEN:-}" ]] || [[ "${CONTROL_PANEL_TOKEN}" == "change_me_control_panel_token" ]]; then
  if [[ "${DRY_RUN}" == "true" ]]; then
    CONTROL_PANEL_TOKEN="<generated-via-openssl-rand-hex-24>"
  else
    if ! command -v openssl >/dev/null 2>&1; then
      echo "[ERROR] openssl is required to generate CONTROL_PANEL_TOKEN." >&2
      exit 1
    fi
    CONTROL_PANEL_TOKEN="$(openssl rand -hex 24)"
  fi
fi
export CONTROL_PANEL_TOKEN

export MONITORED_SERVICES="${MONITORED_SERVICES:-}"

DISCOVERED_SERVICES=()
discover_app_systemd_units() {
  if ! command -v systemctl >/dev/null 2>&1; then
    return 0
  fi
  local exclude_re='^(vhub-.*|grafana-server|systemd-.*|dbus.*|ssh|sshd|getty@.*|serial-getty@.*|user@.*|polkit|rsyslog|syslog.*|cron|crond|atd|snapd.*|unattended-upgrades|ModemManager|NetworkManager.*|wpa_supplicant|udisks2|upower|accounts-daemon|avahi-daemon|bluetooth|cups.*|irqbalance|multipathd|thermald|packagekit|fwupd|qemu-guest-agent|cloud-.*|waagent|amazon-ssm-agent|acpid|apparmor|auditd|blkmapd|console-.*|dm-event|haveged|iscsid|lvm2-.*|mdmonitor|networkd-dispatcher|rpcbind|smartd|ufw|chrony|chronyd|ntp|ntpd)$'
  local unit
  while IFS= read -r unit; do
    unit="${unit%.service}"
    [[ -z "${unit}" ]] && continue
    if [[ ! "${unit}" =~ ${exclude_re} ]]; then
      DISCOVERED_SERVICES+=("${unit}")
    fi
  done < <(systemctl list-units --type=service --state=running --no-legend --no-pager --plain 2>/dev/null | awk '{print $1}' | sort -u || true)
}

build_unit_include_args() {
  local csv="$1"
  local units=() raw=() u joined
  IFS=',' read -ra raw <<< "${csv}"
  for u in "${raw[@]}"; do
    u="${u#"${u%%[![:space:]]*}"}"
    u="${u%"${u##*[![:space:]]}"}"
    u="${u%.service}"
    [[ -n "${u}" ]] && units+=("${u}")
  done
  if [[ "${#units[@]}" -gt 0 ]]; then
    joined="$(IFS='|'; echo "${units[*]}")"
    printf -- '--collector.systemd --collector.systemd.unit-include="(%s)\\.service"' "${joined}"
  fi
}

discover_app_systemd_units

if [[ -z "${MONITORED_SERVICES}" ]] && [[ "${DRY_RUN}" != "true" ]] && [[ -t 0 ]] && [[ "${#DISCOVERED_SERVICES[@]}" -gt 0 ]]; then
  echo ""
  echo "Discovered running application services:"
  for i in "${!DISCOVERED_SERVICES[@]}"; do
    echo "  $((i + 1))) ${DISCOVERED_SERVICES[$i]}"
  done
  read -r -p "Select services to monitor (e.g. 1,2,3, 'all', or Enter to skip): " _selection
  _selection="${_selection#"${_selection%%[![:space:]]*}"}"
  _selection="${_selection%"${_selection##*[![:space:]]}"}"
  if [[ "${_selection,,}" == "all" ]]; then
    MONITORED_SERVICES="$(IFS=','; echo "${DISCOVERED_SERVICES[*]}")"
  elif [[ -n "${_selection}" ]]; then
    _picked=()
    IFS=',' read -ra _idxs <<< "${_selection}"
    for _idx in "${_idxs[@]}"; do
      _idx="${_idx#"${_idx%%[![:space:]]*}"}"
      _idx="${_idx%"${_idx##*[![:space:]]}"}"
      if [[ "${_idx}" =~ ^[0-9]+$ ]] && (( _idx >= 1 && _idx <= ${#DISCOVERED_SERVICES[@]} )); then
        _picked+=("${DISCOVERED_SERVICES[$((_idx - 1))]}")
      else
        echo "[WARN] Ignoring invalid selection index: ${_idx}" >&2
      fi
    done
    if [[ "${#_picked[@]}" -gt 0 ]]; then
      MONITORED_SERVICES="$(IFS=','; echo "${_picked[*]}")"
    fi
  fi
fi
export MONITORED_SERVICES

NODE_EXPORTER_SYSTEMD_ARGS="$(build_unit_include_args "${MONITORED_SERVICES}")"
export NODE_EXPORTER_SYSTEMD_ARGS

ENVSUBST_VARS='${VPN_INTERFACE} ${VPN_IP} ${INSTALL_DIR} ${VHUB_USER} ${VHUB_GROUP} ${PROMETHEUS_BIN} ${ALERTMANAGER_BIN} ${PROMETHEUS_PORT} ${ALERTMANAGER_PORT} ${GRAFANA_PORT} ${GRAFANA_CADDY_ADDRESS} ${CONTROL_PANEL_HOST} ${CONTROL_PANEL_PORT} ${BOT_WEBHOOK_HOST} ${BOT_WEBHOOK_PORT} ${NODE_EXPORTER_PORT} ${NODE_EXPORTER_SYSTEMD_ARGS} ${LANG_LOWER} ${GF_DEFAULT_LANGUAGE}'

TEMPLATES=(
  "prometheus.yml.tpl:prometheus.yml"
  "alertmanager.yml.tpl:alertmanager.yml"
  "Caddyfile.snippet.tpl:Caddyfile.snippet"
  "systemd/vhub-prometheus.service.tpl:systemd/vhub-prometheus.service"
  "systemd/vhub-alertmanager.service.tpl:systemd/vhub-alertmanager.service"
  "systemd/vhub-control-panel.service.tpl:systemd/vhub-control-panel.service"
  "systemd/vhub-telegram-bot.service.tpl:systemd/vhub-telegram-bot.service"
  "systemd/vhub-node-exporter.service.tpl:systemd/vhub-node-exporter.service"
  "systemd/grafana-limits.conf.tpl:systemd/grafana-limits.conf"
)

echo ""
echo "Templates to render:"
for entry in "${TEMPLATES[@]}"; do
  src="${SCRIPT_DIR}/${entry%%:*}"
  dst="${RENDERED_DIR}/${entry##*:}"
  if [[ ! -f "${src}" ]]; then
    echo "  [ERROR] Missing template: ${src}" >&2
    exit 1
  fi
  echo "  ${src} -> ${dst}"
done

if [[ "${DRY_RUN}" == "true" ]]; then
  echo ""
  if [[ "${#DISCOVERED_SERVICES[@]}" -gt 0 ]]; then
    _candidates_csv="$(IFS=','; echo "${DISCOVERED_SERVICES[*]}")"
    echo "[DRY-RUN] Discovered candidate services: ${_candidates_csv}"
  else
    _candidates_csv=""
    echo "[DRY-RUN] Discovered candidate services: <none>"
  fi
  echo "[DRY-RUN] MONITORED_SERVICES=${MONITORED_SERVICES:-<empty>}"
  if [[ -n "${NODE_EXPORTER_SYSTEMD_ARGS}" ]]; then
    echo "[DRY-RUN] NODE_EXPORTER_SYSTEMD_ARGS=${NODE_EXPORTER_SYSTEMD_ARGS}"
  elif [[ -n "${_candidates_csv}" ]]; then
    echo "[DRY-RUN] Candidate unit-include preview: $(build_unit_include_args "${_candidates_csv}")"
  else
    echo "[DRY-RUN] NODE_EXPORTER_SYSTEMD_ARGS=<empty>"
  fi
  if id -nG "${VHUB_USER}" 2>/dev/null | grep -qw "systemd-journal"; then
    echo "[DRY-RUN] systemd-journal access for ${VHUB_USER}: OK"
  else
    echo "[DRY-RUN] systemd-journal access for ${VHUB_USER}: NOT YET CONFIGURED (run bootstrap_vds.sh or usermod -aG systemd-journal ${VHUB_USER})"
  fi
  echo "[DRY-RUN] Grafana provisioning: ${INSTALL_DIR}/server/grafana/provisioning (datasource -> http://127.0.0.1:${PROMETHEUS_PORT})"
  echo "[DRY-RUN] Planned .env path: ${ENV_FILE} (DEV_MODE=${DEV_MODE}, CONTROL_PANEL_HOST=${CONTROL_PANEL_HOST})"
  echo "[DRY-RUN] Diagnostics complete. No files were written to disk."
  exit 0
fi

if ! command -v envsubst >/dev/null 2>&1; then
  echo "[ERROR] envsubst (gettext) is required to render templates." >&2
  exit 1
fi

# ---------------------------------------------------------------------------
# 4. Write production .env and render templates
# ---------------------------------------------------------------------------
mkdir -p "$(dirname "${ENV_FILE}")" "${RENDERED_DIR}/systemd"

umask 077
cat > "${ENV_FILE}" <<EOF
# Generated by install_visibility_hub.sh (production)
DEFAULT_LANG=${DEFAULT_LANG}
VPN_INTERFACE=${VPN_INTERFACE}
VPN_IP=${VPN_IP}
GRAFANA_ADMIN_USER=${GRAFANA_ADMIN_USER}
GRAFANA_ADMIN_PASSWORD=${GRAFANA_ADMIN_PASSWORD}
GRAFANA_PORT=${GRAFANA_PORT}
TELEGRAM_BOT_TOKEN=${TELEGRAM_BOT_TOKEN}
TELEGRAM_ADMIN_ID=${TELEGRAM_ADMIN_ID}
TELEGRAM_ALLOWED_CHAT_IDS=${TELEGRAM_ALLOWED_CHAT_IDS}
PROMETHEUS_URL=${PROMETHEUS_URL}
PROMETHEUS_PORT=${PROMETHEUS_PORT}
ALERTMANAGER_PORT=${ALERTMANAGER_PORT}
NODE_EXPORTER_PORT=${NODE_EXPORTER_PORT}
MONITORED_SERVICES=${MONITORED_SERVICES}
BOT_WEBHOOK_HOST=${BOT_WEBHOOK_HOST}
BOT_WEBHOOK_PORT=${BOT_WEBHOOK_PORT}
BOT_LANG=${BOT_LANG}
CONTROL_PANEL_HOST=${CONTROL_PANEL_HOST}
CONTROL_PANEL_PORT=${CONTROL_PANEL_PORT}
CONTROL_PANEL_TOKEN=${CONTROL_PANEL_TOKEN}
DEV_MODE=${DEV_MODE}
EOF

for entry in "${TEMPLATES[@]}"; do
  src="${SCRIPT_DIR}/${entry%%:*}"
  dst="${RENDERED_DIR}/${entry##*:}"
  mkdir -p "$(dirname "${dst}")"
  envsubst "${ENVSUBST_VARS}" < "${src}" > "${dst}"
done

echo ""
echo "[OK] Production .env written to: ${ENV_FILE}"
echo "[OK] Rendered configs written to: ${RENDERED_DIR}"

if [[ "${APPLY}" == "true" ]]; then
  echo ""
  echo "[INFO] Applying systemd units and Alertmanager config..."
  mkdir -p /etc/systemd/system/grafana-server.service.d
  cp "${RENDERED_DIR}/systemd/grafana-limits.conf" /etc/systemd/system/grafana-server.service.d/limits.conf
  cp "${RENDERED_DIR}/systemd/"*.service /etc/systemd/system/
  mkdir -p "${INSTALL_DIR}/server/deploy" "${INSTALL_DIR}/server/prometheus"
  cp "${RENDERED_DIR}/alertmanager.yml" "${INSTALL_DIR}/server/deploy/alertmanager.yml"
  cp "${RENDERED_DIR}/prometheus.yml" "${INSTALL_DIR}/server/prometheus/prometheus.yml"
  chown "${VHUB_USER}:${VHUB_GROUP}" "${INSTALL_DIR}/server/prometheus/prometheus.yml"

  GRAFANA_PROV_DIR="${INSTALL_DIR}/server/grafana/provisioning"
  GRAFANA_DS_FILE="${GRAFANA_PROV_DIR}/datasources/prometheus.yml"
  if [[ -f "${GRAFANA_DS_FILE}" ]]; then
    sed -i -E "1s/^\xEF\xBB\xBF//; s|url: http://127\.0\.0\.1:[0-9]+|url: http://127.0.0.1:${PROMETHEUS_PORT}|g" "${GRAFANA_DS_FILE}"
  fi
  if [[ -d "${GRAFANA_PROV_DIR}" ]]; then
    chmod -R a+rX "${GRAFANA_PROV_DIR}"
  fi

  systemctl daemon-reload
  systemctl enable --now vhub-node-exporter vhub-prometheus vhub-alertmanager vhub-control-panel vhub-telegram-bot grafana-server
  echo "[OK] Systemd units installed and services enabled/started."
  echo ""
  echo "Remaining manual step (Caddy):"
  echo "  Include ${RENDERED_DIR}/Caddyfile.snippet from /etc/caddy/Caddyfile (without overwriting the main file) and reload caddy."
else
  echo ""
  echo "Next manual steps (production-safe), or re-run with --apply as root:"
  echo "  1. Copy systemd units from ${RENDERED_DIR}/systemd/*.service to /etc/systemd/system/"
  echo "  2. Copy ${RENDERED_DIR}/systemd/grafana-limits.conf to /etc/systemd/system/grafana-server.service.d/limits.conf"
  echo "  3. Copy ${RENDERED_DIR}/alertmanager.yml to ${INSTALL_DIR}/server/deploy/alertmanager.yml"
  echo "  4. Run: sudo systemctl daemon-reload && sudo systemctl enable --now vhub-prometheus vhub-alertmanager vhub-control-panel vhub-telegram-bot grafana-server"
  echo "  5. Include ${RENDERED_DIR}/Caddyfile.snippet from /etc/caddy/Caddyfile (without overwriting the main file) and reload caddy."
fi
