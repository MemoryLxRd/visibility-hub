# SPDX-License-Identifier: MIT
# Copyright (c) 2026 MemoryLxRd

"""Read-only Dry-Run / Status diagnostics step (no disk writes on remote VDS)."""

from __future__ import annotations

from wizard.config import WizardConfig
from wizard.i18n import Translator
from wizard.ssh_client import SSHClientWrapper
from wizard.steps.common import connect_ssh_in_phase
from wizard.steps.preflight import PreflightResult, run_preflight
from wizard.ui import PhaseTracker

STATUS_PHASES: tuple[tuple[str, str], ...] = (
    ("ssh_connect", "wizard_phase_ssh_connect"),
    ("status_collect", "wizard_phase_status_collect"),
)


def run_status_pipeline(
    config: WizardConfig,
    tr: Translator,
    tracker: PhaseTracker,
) -> PreflightResult:
    """Connect over SSH and collect RAM, ports, VPN, and 6-service states read-only."""
    install_dir = config.install_dir.rstrip("/") or "/opt/visibility-hub"
    ssh = SSHClientWrapper(
        config.master_ssh,
        tr,
        log_fn=tracker.logger.log,
    )
    try:
        connect_ssh_in_phase(ssh, "ssh_connect", tr, tracker)
        return tracker.run_phase(
            "status_collect",
            lambda: run_preflight(
                ssh,
                install_dir=install_dir,
                preferred_vpn_interface=config.vpn_interface,
                tr=tr,
                on_line=tracker.push_output,
                check_existing_env=True,
            ),
            detail_fn=lambda pf: f"{pf.vpn_interface}={pf.vpn_ip}",
        )
    finally:
        ssh.close()
