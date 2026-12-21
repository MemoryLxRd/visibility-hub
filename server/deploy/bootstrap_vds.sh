#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Visibility Hub — Idempotent Linux VDS Bootstrap Script
# Production-safe: does NOT restart docker, does NOT touch /etc/caddy/Caddyfile, does NOT run ufw reset.

set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "[ERROR] This script must be run as root (EUID=0)." >&2
  exit 1
fi

INSTALL_DIR="${INSTALL_DIR:-/opt/visibility-hub}"
VHUB_USER="${VHUB_USER:-visibility-hub}"
VHUB_GROUP="${VHUB_GROUP:-visibility-hub}"
VENV_DIR="${INSTALL_DIR}/venv"

PROMETHEUS_VERSION="${PROMETHEUS_VERSION:-3.2.1}"
ALERTMANAGER_VERSION="${ALERTMANAGER_VERSION:-0.28.0}"

echo "=== Visibility Hub VDS Bootstrap ==="
echo "Install dir: ${INSTALL_DIR}"
echo "System user: ${VHUB_USER}:${VHUB_GROUP}"
echo ""

# ---------------------------------------------------------------------------
# 1. Create system user/group and directory structure
# ---------------------------------------------------------------------------
if ! getent group "${VHUB_GROUP}" >/dev/null 2>&1; then
  groupadd --system "${VHUB_GROUP}"
  echo "[OK] Created system group: ${VHUB_GROUP}"
else
  echo "[OK] System group already exists: ${VHUB_GROUP}"
fi

if ! id -u "${VHUB_USER}" >/dev/null 2>&1; then
  useradd --system --gid "${VHUB_GROUP}" --no-create-home --shell /usr/sbin/nologin "${VHUB_USER}"
  echo "[OK] Created system user: ${VHUB_USER}"
else
  echo "[OK] System user already exists: ${VHUB_USER}"
fi

if getent group systemd-journal >/dev/null 2>&1; then
  usermod -aG systemd-journal "${VHUB_USER}"
  echo "[OK] Added ${VHUB_USER} to systemd-journal group"
fi

mkdir -p \
  "${INSTALL_DIR}/data/prometheus" \
  "${INSTALL_DIR}/data/alertmanager" \
  "${INSTALL_DIR}/logs"
echo "[OK] Ensured directory structure under ${INSTALL_DIR}"

# ---------------------------------------------------------------------------
# 2. Check and install required APT packages
# ---------------------------------------------------------------------------
REQUIRED_PACKAGES=(
  git
  curl
  wget
  python3-venv
  gettext-base
  ca-certificates
  gnupg
)

MISSING_PACKAGES=()
for pkg in "${REQUIRED_PACKAGES[@]}"; do
  if ! dpkg -s "${pkg}" >/dev/null 2>&1; then
    MISSING_PACKAGES+=("${pkg}")
  fi
done

if [[ "${#MISSING_PACKAGES[@]}" -gt 0 ]]; then
  echo "[INFO] Installing missing APT packages: ${MISSING_PACKAGES[*]}"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y
  apt-get install -y --no-install-recommends "${MISSING_PACKAGES[@]}"
  echo "[OK] Installed missing APT packages."
else
  echo "[OK] All required APT packages are already installed."
fi

# ---------------------------------------------------------------------------
# 3. Install Prometheus (v3.2.1) and Alertmanager (v0.28.0) linux-amd64
# ---------------------------------------------------------------------------
ARCH="$(uname -m)"
if [[ "${ARCH}" != "x86_64" ]]; then
  echo "[ERROR] Unsupported architecture '${ARCH}'. Official linux-amd64 binaries require x86_64." >&2
  exit 1
fi

install_github_tarball_binaries() {
  local name="$1"
  local url="$2"
  local folder="$3"
  shift 3
  local binaries=("$@")

  local tmp_dir
  tmp_dir="$(mktemp -d)"
  trap 'rm -rf "${tmp_dir}"' RETURN

  echo "[INFO] Downloading ${name} from ${url}..."
  curl -fsSL "${url}" -o "${tmp_dir}/archive.tar.gz"
  tar -xzf "${tmp_dir}/archive.tar.gz" -C "${tmp_dir}"

  local bin
  for bin in "${binaries[@]}"; do
    install -m 0755 "${tmp_dir}/${folder}/${bin}" "/usr/local/bin/${bin}"
  done

  rm -rf "${tmp_dir}"
  trap - RETURN
  echo "[OK] Installed ${name} binaries (${binaries[*]}) to /usr/local/bin/"
}

if ! command -v prometheus >/dev/null 2>&1; then
  PROM_FOLDER="prometheus-${PROMETHEUS_VERSION}.linux-amd64"
  PROM_URL="https://github.com/prometheus/prometheus/releases/download/v${PROMETHEUS_VERSION}/${PROM_FOLDER}.tar.gz"
  install_github_tarball_binaries "Prometheus v${PROMETHEUS_VERSION}" "${PROM_URL}" "${PROM_FOLDER}" prometheus promtool
else
  echo "[OK] prometheus already in PATH: $(command -v prometheus)"
fi

if ! command -v alertmanager >/dev/null 2>&1; then
  AM_FOLDER="alertmanager-${ALERTMANAGER_VERSION}.linux-amd64"
  AM_URL="https://github.com/prometheus/alertmanager/releases/download/v${ALERTMANAGER_VERSION}/${AM_FOLDER}.tar.gz"
  install_github_tarball_binaries "Alertmanager v${ALERTMANAGER_VERSION}" "${AM_URL}" "${AM_FOLDER}" alertmanager amtool
else
  echo "[OK] alertmanager already in PATH: $(command -v alertmanager)"
fi

# ---------------------------------------------------------------------------
# 4. Install Grafana from official APT repository and disable autostart
# ---------------------------------------------------------------------------
if ! dpkg -s grafana >/dev/null 2>&1; then
  echo "[INFO] Configuring official Grafana APT repository..."
  mkdir -p /etc/apt/keyrings
  curl -fsSL https://apt.grafana.com/gpg.key | gpg --dearmor --yes -o /etc/apt/keyrings/grafana.gpg
  echo "deb [signed-by=/etc/apt/keyrings/grafana.gpg] https://apt.grafana.com stable main" > /etc/apt/sources.list.d/grafana.list

  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y
  apt-get install -y grafana
  echo "[OK] Installed grafana."
else
  echo "[OK] grafana is already installed."
fi

if systemctl list-unit-files grafana-server.service >/dev/null 2>&1; then
  systemctl disable --now grafana-server >/dev/null 2>&1 || true
  echo "[OK] Disabled and stopped grafana-server until MemoryMax drop-in is applied."
fi

# ---------------------------------------------------------------------------
# 5. Create Python venv and install service requirements
# ---------------------------------------------------------------------------
if [[ ! -x "${VENV_DIR}/bin/python" ]]; then
  python3 -m venv "${VENV_DIR}"
  echo "[OK] Created Python virtualenv at ${VENV_DIR}"
else
  echo "[OK] Python virtualenv already exists at ${VENV_DIR}"
fi

REQ_FILES=(
  "${INSTALL_DIR}/server/control_panel/requirements.txt"
  "${INSTALL_DIR}/server/telegram_bot/requirements.txt"
)

for req in "${REQ_FILES[@]}"; do
  if [[ -f "${req}" ]]; then
    echo "[INFO] Installing Python dependencies from ${req}..."
    "${VENV_DIR}/bin/pip" install --no-cache-dir -r "${req}"
    echo "[OK] Installed dependencies from ${req}"
  else
    echo "[INFO] Skipping missing requirements file: ${req}"
  fi
done

# ---------------------------------------------------------------------------
# 6. Set ownership on /opt/visibility-hub
# ---------------------------------------------------------------------------
chown -R "${VHUB_USER}:${VHUB_GROUP}" "${INSTALL_DIR}"
echo "[OK] Ownership set to ${VHUB_USER}:${VHUB_GROUP} on ${INSTALL_DIR}"

echo ""
echo "Bootstrap complete. Next step: run ${INSTALL_DIR}/server/deploy/install_visibility_hub.sh"
