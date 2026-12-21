# SPDX-License-Identifier: MIT
# Copyright (c) 2026 MemoryLxRd

"""Pre-flight server diagnostics: OS, arch, RAM/swap, VPN, ports, units, and existing .env."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from wizard.i18n import Translator
from wizard.ssh_client import SSHClientWrapper

VPN_CANDIDATES: tuple[str, ...] = ("amn0", "wg0", "tun0", "tailscale0")
FALLBACK_BIND_IP: str = "127.0.0.1"
MIN_FREE_RAM_MB: int = 500

VHUB_SERVICES: tuple[str, ...] = (
    "vhub-node-exporter",
    "vhub-prometheus",
    "vhub-alertmanager",
    "vhub-control-panel",
    "vhub-telegram-bot",
    "grafana-server",
)

PORT_ENV_KEYS: tuple[str, ...] = (
    "CONTROL_PANEL_PORT",
    "BOT_WEBHOOK_PORT",
    "PROMETHEUS_PORT",
    "ALERTMANAGER_PORT",
    "GRAFANA_PORT",
    "NODE_EXPORTER_PORT",
)

SYSTEM_UNIT_EXCLUDE_RE = re.compile(
    r"^(vhub-.*|grafana-server|systemd-.*|dbus.*|ssh|sshd|getty@.*|serial-getty@.*|"
    r"user@.*|polkit|rsyslog|syslog.*|cron|crond|atd|snapd.*|unattended-upgrades|"
    r"ModemManager|NetworkManager.*|wpa_supplicant|udisks2|upower|accounts-daemon|"
    r"avahi-daemon|bluetooth|cups.*|irqbalance|multipathd|thermald|packagekit|"
    r"fwupd|qemu-guest-agent|cloud-.*|waagent|amazon-ssm-agent|acpid|apparmor|"
    r"auditd|blkmapd|console-.*|dm-event|haveged|iscsid|lvm2-.*|mdmonitor|"
    r"networkd-dispatcher|rpcbind|smartd|ufw|chrony|chronyd|ntp|ntpd)$"
)

_IP_LINE_RE = re.compile(r"^\d+:\s+([^\s:@]+)(?:@[^\s:]+)?\s+inet\s+(\d+\.\d+\.\d+\.\d+)/\d+")
_PORT_TAIL_RE = re.compile(r":(\d+)$")


@dataclass(slots=True)
class PreflightResult:
    """Structured VDS inspection summary produced before deployment."""

    os_name: str
    os_id: str
    arch: str
    ram_total_mb: int
    ram_available_mb: int
    swap_total_mb: int
    swap_free_mb: int
    low_ram_warning: bool
    interfaces: dict[str, str]
    vpn_interface: str
    vpn_ip: str
    vpn_fallback_used: bool
    listening_ports: list[int]
    discovered_services: list[str]
    env_path: str
    is_upgrade: bool
    existing_env: dict[str, str] = field(default_factory=dict)
    preserved_ports: dict[str, str] = field(default_factory=dict)
    vhub_service_statuses: dict[str, str] = field(default_factory=dict)


def parse_os_release(raw: str) -> tuple[str, str]:
    """Parse /etc/os-release into (PRETTY_NAME, ID)."""
    data: dict[str, str] = {}
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        k, v = stripped.split("=", 1)
        v = v.strip().strip('"').strip("'")
        data[k.strip()] = v
    pretty = data.get("PRETTY_NAME") or data.get("NAME") or "Linux"
    os_id = data.get("ID", "linux").lower()
    return pretty, os_id


def parse_meminfo(raw: str) -> tuple[int, int, int, int]:
    """Parse /proc/meminfo into (ram_total_mb, ram_available_mb, swap_total_mb, swap_free_mb)."""
    kb: dict[str, int] = {}
    for line in raw.splitlines():
        if ":" not in line:
            continue
        key, rest = line.split(":", 1)
        parts = rest.strip().split()
        if parts and parts[0].isdigit():
            kb[key.strip()] = int(parts[0])
    total_kb = kb.get("MemTotal", 0)
    avail_kb = kb.get("MemAvailable", kb.get("MemFree", 0))
    swap_total_kb = kb.get("SwapTotal", 0)
    swap_free_kb = kb.get("SwapFree", 0)
    return (
        total_kb // 1024,
        avail_kb // 1024,
        swap_total_kb // 1024,
        swap_free_kb // 1024,
    )


def parse_ip_addr_show(raw: str) -> dict[str, str]:
    """Parse `ip -4 -o addr show` output into {interface_name: ipv4_address}."""
    interfaces: dict[str, str] = {}
    for line in raw.splitlines():
        match = _IP_LINE_RE.match(line.strip())
        if not match:
            continue
        iface, ipv4 = match.group(1), match.group(2)
        if iface not in interfaces:
            interfaces[iface] = ipv4
    return interfaces


def select_vpn_interface(
    interfaces: dict[str, str],
    preferred: str = "",
) -> tuple[str, str, bool]:
    """Select active VPN interface/IPv4 or fall back safely to 127.0.0.1 (never 0.0.0.0)."""
    candidates: list[str] = []
    pref = preferred.strip()
    if pref:
        candidates.append(pref)
    for name in VPN_CANDIDATES:
        if name not in candidates:
            candidates.append(name)

    for iface in candidates:
        ip = interfaces.get(iface, "").strip()
        if ip and ip != "0.0.0.0":
            return iface, ip, False

    return pref or VPN_CANDIDATES[0], FALLBACK_BIND_IP, True


def parse_ss_ports(raw: str) -> list[int]:
    """Extract unique sorted listening TCP ports from `ss -tlnH` output."""
    ports: set[int] = set()
    for line in raw.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        local_addr = fields[3]
        match = _PORT_TAIL_RE.search(local_addr)
        if match:
            port = int(match.group(1))
            if 1 <= port <= 65535:
                ports.add(port)
    return sorted(ports)


def filter_app_services(raw: str) -> list[str]:
    """Extract running application systemd services, excluding OS noise and vhub-*."""
    found: set[str] = set()
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        unit = stripped.split()[0]
        if unit.endswith(".service"):
            unit = unit[: -len(".service")]
        if not unit:
            continue
        if not SYSTEM_UNIT_EXCLUDE_RE.match(unit):
            found.add(unit)
    return sorted(found)


def parse_dotenv_text(raw: str) -> dict[str, str]:
    """Parse key=value pairs from an existing .env file."""
    parsed: dict[str, str] = {}
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        if stripped.startswith("export "):
            stripped = stripped[len("export ") :].strip()
        key, val = stripped.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and (
            (val.startswith('"') and val.endswith('"'))
            or (val.startswith("'") and val.endswith("'"))
        ):
            val = val[1:-1]
        if key:
            parsed[key] = val
    return parsed


def build_unit_include_args(csv_services: str) -> str:
    """Build node_exporter --collector.systemd flags matching install_visibility_hub.sh."""
    units: list[str] = []
    for part in csv_services.split(","):
        cleaned = part.strip()
        if cleaned.endswith(".service"):
            cleaned = cleaned[: -len(".service")]
        if cleaned and cleaned not in units:
            units.append(cleaned)
    if not units:
        return ""
    joined = "|".join(units)
    return f'--collector.systemd --collector.systemd.unit-include="({joined})\\.service"'


def run_preflight(
    ssh: SSHClientWrapper,
    install_dir: str,
    preferred_vpn_interface: str = "",
    tr: Translator | None = None,
    on_line: Callable[[str], None] | None = None,
    check_existing_env: bool = True,
) -> PreflightResult:
    """Run read-only pre-flight checks on a remote VDS via SSH/SFTP."""
    os_raw = ssh.run_stream("cat /etc/os-release 2>/dev/null || true", check=False).stdout
    os_name, os_id = parse_os_release(os_raw)

    arch_res = ssh.run_stream("uname -m", check=True)
    arch = arch_res.stdout.strip().splitlines()[-1] if arch_res.stdout.strip() else "unknown"

    mem_raw = ssh.run_stream("cat /proc/meminfo", check=True).stdout
    ram_total_mb, ram_avail_mb, swap_total_mb, swap_free_mb = parse_meminfo(mem_raw)
    low_ram_warning = ram_avail_mb < MIN_FREE_RAM_MB

    ip_raw = ssh.run_stream("ip -4 -o addr show 2>/dev/null || true", check=False).stdout
    interfaces = parse_ip_addr_show(ip_raw)
    vpn_iface, vpn_ip, vpn_fallback = select_vpn_interface(interfaces, preferred_vpn_interface)

    ss_raw = ssh.run_stream("ss -tlnH 2>/dev/null || true", check=False).stdout
    listening_ports = parse_ss_ports(ss_raw)

    units_raw = ssh.run_stream(
        "systemctl list-units --type=service --state=running --no-legend --no-pager --plain 2>/dev/null || true",
        check=False,
    ).stdout
    discovered_services = filter_app_services(units_raw)

    svc_cmd = (
        "for s in "
        + " ".join(VHUB_SERVICES)
        + '; do st=$(systemctl is-active "$s" 2>/dev/null || true); echo "$s=${st:-inactive}"; done'
    )
    svc_raw = ssh.run_stream(svc_cmd, check=False).stdout
    vhub_statuses: dict[str, str] = {svc: "inactive" for svc in VHUB_SERVICES}
    for line in svc_raw.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            if k.strip() in vhub_statuses:
                vhub_statuses[k.strip()] = v.strip() or "inactive"

    env_path = posixpath.join(install_dir.rstrip("/") or "/opt/visibility-hub", ".env")
    is_upgrade = False
    existing_env: dict[str, str] = {}
    preserved_ports: dict[str, str] = {}

    if check_existing_env:
        can_sudo = ssh.is_root or ssh.sudo_passwordless or bool(ssh.config.sudo_password)
        env_text = ssh.read_remote_file(env_path, sudo=can_sudo)
        if env_text is not None:
            is_upgrade = True
            existing_env = parse_dotenv_text(env_text)
            for key in PORT_ENV_KEYS:
                val = existing_env.get(key, "").strip()
                if val.isdigit() and 1 <= int(val) <= 65535:
                    preserved_ports[key] = val
        elif not can_sudo and ssh.remote_exists(env_path, sudo=False):
            is_upgrade = True

    if on_line is not None and tr is not None:
        on_line(
            tr.t(
                "wizard_preflight_summary_line",
                os_name=os_name,
                arch=arch,
                ram_free=ram_avail_mb,
                ram_total=ram_total_mb,
                vpn_iface=vpn_iface,
                vpn_ip=vpn_ip,
            )
        )
        if low_ram_warning:
            on_line(
                tr.t(
                    "wizard_preflight_low_ram_warn",
                    free_mb=ram_avail_mb,
                    swap_mb=swap_free_mb,
                )
            )
        if vpn_fallback:
            on_line(tr.t("wizard_preflight_vpn_fallback_warn"))
        if is_upgrade:
            on_line(tr.t("wizard_preflight_upgrade_prompt", env_path=env_path))

    return PreflightResult(
        os_name=os_name,
        os_id=os_id,
        arch=arch,
        ram_total_mb=ram_total_mb,
        ram_available_mb=ram_avail_mb,
        swap_total_mb=swap_total_mb,
        swap_free_mb=swap_free_mb,
        low_ram_warning=low_ram_warning,
        interfaces=interfaces,
        vpn_interface=vpn_iface,
        vpn_ip=vpn_ip,
        vpn_fallback_used=vpn_fallback,
        listening_ports=listening_ports,
        discovered_services=discovered_services,
        env_path=env_path,
        is_upgrade=is_upgrade,
        existing_env=existing_env,
        preserved_ports=preserved_ports,
        vhub_service_statuses=vhub_statuses,
    )
