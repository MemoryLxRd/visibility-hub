# SPDX-License-Identifier: MIT
# Copyright (c) 2026 MemoryLxRd

"""Worker Node attachment pipeline: lightweight node_exporter + Master JSON target."""

from __future__ import annotations

import json
import posixpath
import shlex
from collections.abc import Callable
from dataclasses import dataclass

from wizard.config import WizardConfig
from wizard.i18n import Translator
from wizard.paths import get_runtime_root
from wizard.ssh_client import SSHClientWrapper
from wizard.steps.common import (
    connect_ssh_in_phase,
    ensure_node_exporter_binary,
    wait_for_services_active,
)
from wizard.steps.preflight import (
    FALLBACK_BIND_IP,
    PreflightResult,
    build_unit_include_args,
    parse_dotenv_text,
    parse_ip_addr_show,
    run_preflight,
    select_vpn_interface,
)
from wizard.ui import PhaseTracker

WORKER_PHASES: tuple[tuple[str, str], ...] = (
    ("worker_ssh", "wizard_phase_worker_ssh"),
    ("worker_preflight", "wizard_phase_worker_preflight"),
    ("worker_install_exporter", "wizard_phase_worker_install_exporter"),
    ("worker_verify", "wizard_phase_worker_verify"),
    ("master_register_target", "wizard_phase_master_register_target"),
)

_WORKER_UNIT_PATH = "/etc/systemd/system/vhub-node-exporter.service"


@dataclass(slots=True)
class WorkerDeployResult:
    """Summary values collected after Worker Node attachment."""

    node_name: str
    endpoint: str
    vpn_interface: str
    service_state: str
    target_json: str
    target_path: str
    expected_master_target_path: str
    uploaded_to_master: bool
    prometheus_reload_status: str
    preflight: PreflightResult


def build_worker_target_json(
    node_name: str,
    vpn_ip: str,
    port: int,
    vpn_interface: str,
) -> str:
    """Generate Prometheus file_sd_configs JSON target for a Worker Node."""
    if vpn_ip.strip() == "0.0.0.0":
        raise ValueError("Refusing to generate target with 0.0.0.0")
    payload = [
        {
            "targets": [f"{vpn_ip}:{port}"],
            "labels": {
                "node": node_name.strip(),
                "role": "worker",
                "vpn_interface": vpn_interface.strip(),
            },
        }
    ]
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def render_worker_node_exporter_unit(
    vpn_ip: str,
    port: int,
    monitored_services: str = "",
) -> str:
    """Render systemd unit for lightweight Worker node_exporter (MemoryMax=50M)."""
    cleaned_ip = vpn_ip.strip()
    if not cleaned_ip or cleaned_ip == "0.0.0.0":
        raise ValueError("Worker node_exporter must bind to VPN IP or 127.0.0.1, never 0.0.0.0")

    systemd_args = build_unit_include_args(monitored_services)
    exec_line = f"/usr/local/bin/node_exporter --web.listen-address={cleaned_ip}:{port}"
    if systemd_args:
        exec_line = f"{exec_line} {systemd_args}"

    return "\n".join(
        [
            "[Unit]",
            "Description=Visibility Hub Node Exporter (Worker)",
            "After=network-online.target",
            "Wants=network-online.target",
            "",
            "[Service]",
            "Type=simple",
            "User=visibility-hub",
            "Group=visibility-hub",
            "MemoryMax=50M",
            f"ExecStart={exec_line}",
            "Restart=on-failure",
            "RestartSec=5",
            "",
            "[Install]",
            "WantedBy=multi-user.target",
            "",
        ]
    )


def run_worker_pipeline(
    config: WizardConfig,
    tr: Translator,
    tracker: PhaseTracker,
    resolve_vpn_conflict: Callable[[str, str, PhaseTracker], str | None] | None = None,
) -> WorkerDeployResult:
    """Install lightweight node_exporter on Worker VDS and register target on Master."""
    node_name = config.worker_node_name.strip() or "worker-1"
    exporter_port = config.worker_node_exporter_port
    install_dir = config.install_dir.rstrip("/") or "/opt/visibility-hub"
    expected_master_target_path = posixpath.join(
        install_dir, "server", "prometheus", "targets", "nodes", f"{node_name}.json"
    )

    worker_ssh = SSHClientWrapper(
        config.worker_ssh,
        tr,
        log_fn=tracker.logger.log,
    )
    try:
        # Phase 1: Worker SSH connect
        connect_ssh_in_phase(worker_ssh, "worker_ssh", tr, tracker)

        # Phase 2: Worker Pre-Flight
        preflight: PreflightResult = tracker.run_phase(
            "worker_preflight",
            lambda: run_preflight(
                worker_ssh,
                install_dir=install_dir,
                preferred_vpn_interface=config.worker_vpn_interface,
                tr=tr,
                on_line=tracker.push_output,
                check_existing_env=False,
            ),
            detail_fn=lambda pf: f"{pf.vpn_interface}={pf.vpn_ip}",
        )
        endpoint = f"{preflight.vpn_ip}:{exporter_port}"

        # Phase 3: Install lightweight node_exporter + systemd unit
        def _install_exporter() -> None:
            user_setup_cmd = "\n".join(
                [
                    "set -euo pipefail",
                    "getent group visibility-hub >/dev/null 2>&1 || groupadd --system visibility-hub",
                    "id -u visibility-hub >/dev/null 2>&1 || useradd --system --gid visibility-hub --no-create-home --shell /usr/sbin/nologin visibility-hub",
                    "if getent group systemd-journal >/dev/null 2>&1; then usermod -aG systemd-journal visibility-hub; fi",
                ]
            )
            worker_ssh.run_stream(
                user_setup_cmd,
                sudo=True,
                check=True,
                on_line=tracker.push_output,
                log_label="ensure visibility-hub user on worker",
            )
            ensure_node_exporter_binary(
                worker_ssh,
                preflight.arch,
                config.worker_node_exporter_version,
                tr,
                on_line=tracker.push_output,
            )
            unit_content = render_worker_node_exporter_unit(
                preflight.vpn_ip,
                exporter_port,
                config.worker_monitored_services,
            )
            worker_ssh.write_remote_file(_WORKER_UNIT_PATH, unit_content, mode=0o644, sudo=True)
            worker_ssh.run_stream(
                "systemctl daemon-reload && systemctl enable vhub-node-exporter && systemctl restart vhub-node-exporter",
                sudo=True,
                check=True,
                on_line=tracker.push_output,
                log_label="enable and start vhub-node-exporter",
            )

        tracker.run_phase(
            "worker_install_exporter",
            _install_exporter,
            detail_fn=lambda _res: tr.t(
                "wizard_worker_endpoint_detail",
                ip=preflight.vpn_ip,
                port=exporter_port,
            ),
        )

        # Phase 4: Verify vhub-node-exporter active + /metrics responds
        def _verify_worker() -> str:
            statuses = wait_for_services_active(
                worker_ssh,
                ["vhub-node-exporter"],
                retries=5,
                delay_s=1.5,
            )
            state = statuses.get("vhub-node-exporter", "inactive")
            metrics_url = f"http://{endpoint}/metrics"
            if state != "active":
                worker_ssh.run_stream(
                    "journalctl -u vhub-node-exporter -n 15 --no-pager || true",
                    sudo=True,
                    check=False,
                    on_line=tracker.push_output,
                )
                raise RuntimeError(
                    tr.t("wizard_worker_verify_failed", url=metrics_url, error=state)
                )

            probe_cmd = (
                f"if command -v curl >/dev/null 2>&1; then "
                f"curl -fsS --max-time 5 {shlex.quote(metrics_url)} | head -n 3; "
                f"else python3 -c 'import sys, urllib.request; "
                f"print(urllib.request.urlopen(sys.argv[1], timeout=5).read(256).decode(\"utf-8\", \"ignore\"))' "
                f"{shlex.quote(metrics_url)}; fi"
            )
            probe = worker_ssh.run_stream(
                probe_cmd,
                sudo=False,
                check=False,
                on_line=tracker.push_output,
                log_label=f"probe {metrics_url}",
            )
            if probe.exit_code != 0:
                raise RuntimeError(
                    tr.t(
                        "wizard_worker_verify_failed",
                        url=metrics_url,
                        error=probe.stderr.strip() or f"exit {probe.exit_code}",
                    )
                )
            return state

        service_state = tracker.run_phase(
            "worker_verify",
            _verify_worker,
            detail_fn=lambda _st: tr.t("wizard_worker_detail_active", endpoint=endpoint),
        )
    finally:
        worker_ssh.close()

    # Phase 5: Generate JSON target & upload to Master VDS (or save locally)
    target_ip = preflight.vpn_ip
    target_json = build_worker_target_json(
        node_name=node_name,
        vpn_ip=target_ip,
        port=exporter_port,
        vpn_interface=preflight.vpn_interface,
    )

    def _register_target() -> tuple[str, bool, str, str, str]:
        nonlocal target_ip, target_json
        if not config.vds_host.strip():
            local_path = get_runtime_root() / f"{node_name}.json"
            local_path.write_text(target_json, encoding="utf-8")
            msg = tr.t("wizard_worker_target_saved_local", path=str(local_path))
            tracker.push_output(msg)
            return str(local_path), False, tr.t("wizard_status_skipped"), target_json, f"{target_ip}:{exporter_port}"

        if config.vds_host.strip().lower() == config.worker_host.strip().lower():
            raise ValueError(tr.t("wizard_err_worker_same_host", host=config.vds_host.strip()))

        with SSHClientWrapper(
            config.master_ssh,
            tr,
            log_fn=tracker.logger.log,
        ) as master_ssh:
            master_env_text = (
                master_ssh.read_remote_file(posixpath.join(install_dir, ".env"), sudo=True) or ""
            )
            master_env = parse_dotenv_text(master_env_text)
            master_vpn_ip = master_env.get("VPN_IP", "").strip()
            if not master_vpn_ip:
                master_ip_raw = master_ssh.run_stream(
                    "ip -4 -o addr show 2>/dev/null || true",
                    check=False,
                ).stdout
                _, detected_ip, fallback = select_vpn_interface(
                    parse_ip_addr_show(master_ip_raw),
                    config.vpn_interface,
                )
                if not fallback and detected_ip != FALLBACK_BIND_IP:
                    master_vpn_ip = detected_ip

            if master_vpn_ip and target_ip == master_vpn_ip:
                tracker.push_output(tr.t("wizard_worker_vpn_ip_conflict_warn", vpn_ip=target_ip))
                if resolve_vpn_conflict is None:
                    raise RuntimeError(
                        tr.t("wizard_worker_vpn_ip_conflict_err", vpn_ip=target_ip)
                    )
                resolved_ip = resolve_vpn_conflict(target_ip, master_vpn_ip, tracker)
                if not resolved_ip:
                    cancel_msg = tr.t("wizard_worker_target_cancelled")
                    tracker.push_output(cancel_msg)
                    return cancel_msg, False, tr.t("wizard_status_skipped"), target_json, f"{target_ip}:{exporter_port}"
                target_ip = resolved_ip.strip()
                target_json = build_worker_target_json(
                    node_name=node_name,
                    vpn_ip=target_ip,
                    port=exporter_port,
                    vpn_interface=preflight.vpn_interface,
                )

            master_ssh.write_remote_file(
                expected_master_target_path,
                target_json,
                mode=0o644,
                sudo=True,
            )
            master_ssh.run_stream(
                f"chown visibility-hub:visibility-hub {shlex.quote(expected_master_target_path)} 2>/dev/null || true",
                sudo=True,
                check=False,
            )
            tracker.push_output(
                tr.t("wizard_worker_target_uploaded", path=expected_master_target_path)
            )

            prom_port = master_env.get("PROMETHEUS_PORT", "").strip() or "9091"
            reload_url = f"http://127.0.0.1:{prom_port}/-/reload"
            reload_cmd = (
                f"if command -v curl >/dev/null 2>&1; then "
                f"curl -fsS -o /dev/null -w '%{{http_code}}' -X POST --max-time 5 {shlex.quote(reload_url)}; "
                f"else python3 -c 'import sys, urllib.request; "
                f"req = urllib.request.Request(sys.argv[1], method=\"POST\"); "
                f"resp = urllib.request.urlopen(req, timeout=5); "
                f"print(resp.status)' {shlex.quote(reload_url)}; fi"
            )
            reload_res = master_ssh.run_stream(
                reload_cmd,
                sudo=False,
                check=False,
                on_line=tracker.push_output,
                log_label=f"POST {reload_url}",
            )
            if reload_res.exit_code != 0:
                detail = reload_res.stderr.strip() or reload_res.stdout.strip() or f"exit {reload_res.exit_code}"
                raise RuntimeError(
                    tr.t("wizard_worker_prom_reload_failed", url=reload_url, detail=detail)
                )
            reload_status = tr.t("wizard_worker_prom_reloaded")
            return expected_master_target_path, True, reload_status, target_json, f"{target_ip}:{exporter_port}"

    target_path, uploaded, reload_status, final_target_json, final_endpoint = tracker.run_phase(
        "master_register_target",
        _register_target,
        detail_fn=lambda res: res[0],
    )

    return WorkerDeployResult(
        node_name=node_name,
        endpoint=final_endpoint,
        vpn_interface=preflight.vpn_interface,
        service_state=service_state,
        target_json=final_target_json,
        target_path=target_path,
        expected_master_target_path=expected_master_target_path,
        uploaded_to_master=uploaded,
        prometheus_reload_status=reload_status,
        preflight=preflight,
    )
