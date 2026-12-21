# SPDX-License-Identifier: MIT
# Copyright (c) 2026 MemoryLxRd

from __future__ import annotations

import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from server.control_panel.config import BASE_DIR, settings

COOLDOWN_SECONDS = 10
AUDIT_LOG_PATH = BASE_DIR / "logs" / "control_audit.log"

ALLOWED_ACTIONS: dict[str, dict[str, Any]] = {
    "restart_app": {
        "label_key": "action_restart_app",
        "category": "service",
        "prod_cmd": ["systemctl", "restart", settings.APP_SERVICE_NAME],
        "dev_toggle": "app_service",
    },
    "restart_secondary": {
        "label_key": "action_restart_secondary",
        "category": "service",
        "prod_cmd": ["systemctl", "restart", settings.SECONDARY_SERVICE_NAME],
        "dev_toggle": "secondary_service",
    },
    "restart_vpn": {
        "label_key": "action_restart_vpn",
        "category": "network",
        "prod_cmd": ["systemctl", "restart", f"amneziawg@{settings.VPN_INTERFACE}.service"],
        "dev_toggle": "amn0_tunnel",
    },
    "check_logs_app": {
        "label_key": "action_check_logs_app",
        "category": "logs",
        "prod_cmd": ["journalctl", "-u", settings.APP_SERVICE_NAME, "-n", "50", "--no-pager"],
        "dev_logs": (
            "[DEV] journalctl -u app.service -n 5\n"
            "Dec 15 16:40:01 vds-1 app[1042]: INFO Health check OK\n"
            "Dec 15 16:40:15 vds-1 app[1042]: INFO Worker heartbeat active\n"
            "Dec 15 16:40:30 vds-1 app[1042]: INFO DB pool connections=4/20\n"
        ),
    },
    "run_backup_app": {
        "label_key": "action_run_backup_app",
        "category": "backup",
        "prod_cmd": [settings.BACKUP_SCRIPT_PATH],
        "dev_toggle": "backup_overdue",
    },
}

_last_executed: dict[str, float] = {}


class ActionError(Exception):
    """Raised when an allowed action cannot be executed."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _write_audit(action_id: str, status: str, detail: str) -> None:
    """Append an execution record to logs/control_audit.log."""
    AUDIT_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).isoformat()
    mode = "DEV" if settings.DEV_MODE else "PROD"
    safe_detail = detail.replace("\r", " ").replace("\n", " | ")[:500]
    line = f"{ts} | mode={mode} | action={action_id} | status={status} | {safe_detail}\n"
    with AUDIT_LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(line)


def list_allowed_actions() -> list[dict[str, str]]:
    """Return metadata for all declaratively allowed actions."""
    return [
        {
            "id": action_id,
            "label_key": spec["label_key"],
            "category": spec["category"],
        }
        for action_id, spec in ALLOWED_ACTIONS.items()
    ]


def execute_action(action_id: str) -> dict[str, Any]:
    """Execute a whitelisted action with cooldown enforcement and audit logging."""
    if action_id not in ALLOWED_ACTIONS:
        _write_audit(action_id, "DENIED", "Unknown action")
        raise ActionError(f"Action '{action_id}' is not in ALLOWED_ACTIONS", status_code=404)

    now = time.monotonic()
    last = _last_executed.get(action_id)
    if last is not None and (now - last) < COOLDOWN_SECONDS:
        remaining = round(COOLDOWN_SECONDS - (now - last), 1)
        _write_audit(action_id, "COOLDOWN", f"Retry after {remaining}s")
        raise ActionError(f"Cooldown active: retry in {remaining}s", status_code=429)

    spec = ALLOWED_ACTIONS[action_id]
    _last_executed[action_id] = now

    if settings.DEV_MODE:
        return _execute_dev(action_id, spec)
    return _execute_prod(action_id, spec)


def _execute_dev(action_id: str, spec: dict[str, Any]) -> dict[str, Any]:
    """Emulate action execution against the local mock exporter in DEV_MODE."""
    if "dev_logs" in spec:
        output = spec["dev_logs"]
        _write_audit(action_id, "OK", "Returned simulated logs")
        return {"action": action_id, "mode": "dev", "ok": True, "output": output}

    toggle_target = spec["dev_toggle"]
    url = f"{settings.MOCK_EXPORTER_URL.rstrip('/')}/toggle/{toggle_target}"
    try:
        with httpx.Client(timeout=5.0) as client:
            resp = client.get(url)
            resp.raise_for_status()
            output = resp.text
    except httpx.HTTPError as exc:
        _write_audit(action_id, "ERROR", str(exc))
        raise ActionError(f"Dev mock exporter error: {exc}", status_code=502) from exc

    _write_audit(action_id, "OK", output)
    return {"action": action_id, "mode": "dev", "ok": True, "output": output}


def _execute_prod(action_id: str, spec: dict[str, Any]) -> dict[str, Any]:
    """Execute whitelisted system command via subprocess.run without shell=True."""
    cmd: list[str] = spec["prod_cmd"]
    try:
        proc = subprocess.run(
            cmd,
            shell=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        _write_audit(action_id, "ERROR", str(exc))
        raise ActionError(f"Execution failed: {exc}", status_code=500) from exc

    output = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        _write_audit(action_id, f"EXIT_{proc.returncode}", output)
        raise ActionError(
            f"Command exited with code {proc.returncode}: {output.strip()}",
            status_code=500,
        )

    _write_audit(action_id, "OK", output or "Completed")
    return {
        "action": action_id,
        "mode": "prod",
        "ok": True,
        "output": output or "OK",
    }


_UNIT_NAME_RE = re.compile(r"^[a-zA-Z0-9@_.-]{1,128}$")


def find_restart_action(service_name: str) -> str | None:
    """Return action_id from ALLOWED_ACTIONS if service_name is whitelisted for restart."""
    normalized = service_name.strip().removesuffix(".service")
    for action_id, spec in ALLOWED_ACTIONS.items():
        cmd = spec.get("prod_cmd")
        if isinstance(cmd, list) and len(cmd) >= 3 and cmd[0] == "systemctl" and cmd[1] == "restart":
            target = str(cmd[2]).strip()
            if target == service_name.strip() or target.removesuffix(".service") == normalized:
                return action_id
    return None


def _is_allowed_log_unit(unit: str) -> bool:
    """Return True if unit is in MONITORED_SERVICES, APP_SERVICE_NAME, ALLOWED_ACTIONS, vhub-*, or grafana-server."""
    normalized = unit.strip().removesuffix(".service")
    if normalized.startswith("vhub-") or normalized == "grafana-server":
        return True

    allowed: set[str] = {settings.APP_SERVICE_NAME.strip().removesuffix(".service")}
    for item in settings.MONITORED_SERVICES.split(","):
        cleaned = item.strip().removesuffix(".service")
        if cleaned:
            allowed.add(cleaned)

    for spec in ALLOWED_ACTIONS.values():
        cmd = spec.get("prod_cmd")
        if isinstance(cmd, list) and len(cmd) >= 3 and cmd[0] == "systemctl":
            allowed.add(str(cmd[2]).strip().removesuffix(".service"))

    return normalized in allowed


def read_service_logs(service_name: str, lines: int = 50) -> dict[str, Any]:
    """Read recent journalctl lines for a whitelisted systemd unit without shell=True."""
    unit = service_name.strip()
    if not _UNIT_NAME_RE.match(unit):
        raise ActionError("Invalid service unit name", status_code=400)
    if not _is_allowed_log_unit(unit):
        _write_audit(f"logs:{unit}", "DENIED", "Unit not in allowed log whitelist")
        raise ActionError(f"Service '{unit}' is not in allowed log units whitelist", status_code=403)

    safe_lines = max(1, min(lines, 200))
    if settings.DEV_MODE:
        ts = datetime.now(timezone.utc).strftime("%b %d %H:%M:%S")
        output = (
            f"[DEV] journalctl -u {unit} -n {safe_lines} --no-pager\n"
            f"{ts} vds-dev {unit}[1024]: INFO Service heartbeat OK\n"
            f"{ts} vds-dev {unit}[1024]: INFO Listening and healthy\n"
        )
        _write_audit(f"logs:{unit}", "OK", "Returned simulated logs")
        return {"service": unit, "mode": "dev", "ok": True, "output": output}

    cmd = ["journalctl", "-u", unit, "-n", str(safe_lines), "--no-pager"]
    try:
        proc = subprocess.run(
            cmd,
            shell=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        _write_audit(f"logs:{unit}", "ERROR", str(exc))
        raise ActionError(f"Failed to read logs: {exc}", status_code=500) from exc

    output = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        _write_audit(f"logs:{unit}", f"EXIT_{proc.returncode}", output)
        raise ActionError(
            f"journalctl exited with code {proc.returncode}: {output.strip()}",
            status_code=500,
        )

    _write_audit(f"logs:{unit}", "OK", f"Read {safe_lines} lines")
    return {"service": unit, "mode": "prod", "ok": True, "output": output or "No log entries"}
