# SPDX-License-Identifier: MIT
# Copyright (c) 2026 MemoryLxRd

"""Safe uninstall pipeline removing strictly Visibility Hub services and artifacts."""

from __future__ import annotations

import posixpath
import re
import shlex
from dataclasses import dataclass

from wizard.config import WizardConfig
from wizard.i18n import Translator
from wizard.ssh_client import SSHClientWrapper
from wizard.steps.common import connect_ssh_in_phase
from wizard.ui import PhaseTracker

UNINSTALL_PHASES: tuple[tuple[str, str], ...] = (
    ("ssh_connect", "wizard_phase_ssh_connect"),
    ("stop_services", "wizard_phase_uninstall_stop"),
    ("remove_files", "wizard_phase_uninstall_files"),
    ("remove_grafana", "wizard_phase_uninstall_grafana"),
    ("reload_systemd", "wizard_phase_uninstall_reload"),
)

_VHUB_MASTER_UNITS: tuple[str, ...] = (
    "vhub-node-exporter",
    "vhub-prometheus",
    "vhub-alertmanager",
    "vhub-control-panel",
    "vhub-telegram-bot",
)

_SAFE_INSTALL_DIR_RE = re.compile(r"^/[A-Za-z0-9._/-]+$")


@dataclass(slots=True)
class UninstallResult:
    """Summary returned after a safe Visibility Hub uninstall run."""

    scope: str
    host: str
    install_dir: str
    grafana_removed: bool


def validate_safe_install_dir(install_dir: str, tr: Translator) -> str:
    """Ensure install_dir is a safe non-root POSIX path before running rm -rf."""
    cleaned = install_dir.strip().rstrip("/")
    if (
        not cleaned
        or cleaned == "/"
        or not _SAFE_INSTALL_DIR_RE.match(cleaned)
        or "//" in cleaned
        or "/../" in cleaned
        or cleaned.endswith("/..")
    ):
        raise ValueError(tr.t("wizard_err_uninstall_unsafe_dir", path=install_dir))
    return cleaned


def run_uninstall_pipeline(
    config: WizardConfig,
    tr: Translator,
    tracker: PhaseTracker,
    *,
    scope: str = "master",
    remove_grafana: bool = False,
) -> UninstallResult:
    """Safely remove Visibility Hub services/files without touching Caddy, Docker, or VPN."""
    if scope not in {"worker", "master"}:
        raise ValueError(f"Invalid uninstall scope: {scope}")

    install_dir = validate_safe_install_dir(
        config.install_dir or "/opt/visibility-hub",
        tr,
    )
    ssh_cfg = config.worker_ssh if scope == "worker" and config.worker_host.strip() else config.master_ssh
    ssh = SSHClientWrapper(ssh_cfg, tr, log_fn=tracker.logger.log)

    try:
        connect_ssh_in_phase(ssh, "ssh_connect", tr, tracker)

        # Phase 2: Stop and disable strictly vhub-* units
        def _stop_units() -> None:
            units = ("vhub-node-exporter",) if scope == "worker" else _VHUB_MASTER_UNITS
            quoted_units = " ".join(shlex.quote(u) for u in units)
            cmd = (
                f"for u in {quoted_units}; do "
                f'systemctl disable --now "$u" 2>/dev/null || true; '
                f"done"
            )
            ssh.run_stream(
                cmd,
                sudo=True,
                check=True,
                on_line=tracker.push_output,
                log_label=f"stop/disable {' '.join(units)}",
            )

        tracker.run_phase("stop_services", _stop_units)

        # Phase 3: Remove vhub-* unit files, binaries/targets, and INSTALL_DIR (master)
        def _remove_files() -> None:
            if scope == "worker":
                nodes_dir = posixpath.join(
                    install_dir, "server", "prometheus", "targets", "nodes"
                )
                cmd = "\n".join(
                    [
                        "set -euo pipefail",
                        "rm -f /etc/systemd/system/vhub-node-exporter.service",
                        "rm -f /usr/local/bin/node_exporter",
                        f"if [ -d {shlex.quote(nodes_dir)} ]; then",
                        f"  rm -f {shlex.quote(nodes_dir)}/worker-*.json",
                        f"  rmdir {shlex.quote(nodes_dir)} 2>/dev/null || true",
                        "fi",
                    ]
                )
            else:
                unit_paths = " ".join(
                    shlex.quote(f"/etc/systemd/system/{u}.service")
                    for u in _VHUB_MASTER_UNITS
                )
                cmd = "\n".join(
                    [
                        "set -euo pipefail",
                        f"rm -f {unit_paths}",
                        "rm -f /usr/local/bin/node_exporter",
                        "rm -f /etc/systemd/system/grafana-server.service.d/limits.conf",
                        "rmdir /etc/systemd/system/grafana-server.service.d 2>/dev/null || true",
                        f"rm -rf {shlex.quote(install_dir)}",
                        "if id -u visibility-hub >/dev/null 2>&1; then userdel visibility-hub || true; fi",
                        "if getent group visibility-hub >/dev/null 2>&1; then groupdel visibility-hub || true; fi",
                    ]
                )
            ssh.run_stream(
                cmd,
                sudo=True,
                check=True,
                on_line=tracker.push_output,
                log_label=f"remove Visibility Hub files ({scope})",
            )

        tracker.run_phase("remove_files", _remove_files)

        # Phase 4: Optional Grafana removal (only on explicit confirmation in master mode)
        grafana_removed = False
        if scope == "master" and remove_grafana:
            def _remove_grafana() -> None:
                cmd = "\n".join(
                    [
                        "set -euo pipefail",
                        "systemctl disable --now grafana-server 2>/dev/null || true",
                        "if dpkg -s grafana >/dev/null 2>&1; then",
                        "  DEBIAN_FRONTEND=noninteractive apt-get remove -y grafana",
                        "fi",
                    ]
                )
                ssh.run_stream(
                    cmd,
                    sudo=True,
                    check=True,
                    on_line=tracker.push_output,
                    log_label="remove grafana package",
                )

            tracker.run_phase(
                "remove_grafana",
                _remove_grafana,
                detail_fn=lambda _r: tr.t("wizard_uninstall_grafana_removed"),
            )
            grafana_removed = True
        else:
            skip_detail = (
                tr.t("wizard_uninstall_grafana_kept")
                if scope == "master"
                else tr.t("wizard_status_skipped")
            )
            tracker.skip_phase("remove_grafana", skip_detail)

        # Phase 5: systemctl daemon-reload
        tracker.run_phase(
            "reload_systemd",
            lambda: ssh.run_stream(
                "systemctl daemon-reload",
                sudo=True,
                check=True,
                on_line=tracker.push_output,
            ),
            detail_fn=lambda _r: tr.t("wizard_uninstall_done_detail"),
        )

        return UninstallResult(
            scope=scope,
            host=ssh_cfg.host,
            install_dir=install_dir,
            grafana_removed=grafana_removed,
        )
    finally:
        ssh.close()
