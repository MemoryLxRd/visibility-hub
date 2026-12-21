# SPDX-License-Identifier: MIT
# Copyright (c) 2026 MemoryLxRd

"""Master Node deployment pipeline over SSH/SFTP."""

from __future__ import annotations

import posixpath
import shlex
import uuid
from dataclasses import dataclass

from wizard.config import WizardConfig
from wizard.i18n import Translator
from wizard.paths import get_env_example_path, get_locales_dir, get_server_dir
from wizard.ssh_client import SSHClientWrapper
from wizard.steps.common import (
    connect_ssh_in_phase,
    ensure_node_exporter_binary,
    wait_for_services_active,
)
from wizard.steps.preflight import (
    VHUB_SERVICES,
    PreflightResult,
    parse_dotenv_text,
    run_preflight,
)
from wizard.steps.telegram_check import check_telegram, parse_chat_ids, send_telegram_messages
from wizard.ui import PhaseTracker

MASTER_PHASES: tuple[tuple[str, str], ...] = (
    ("ssh_connect", "wizard_phase_ssh_connect"),
    ("preflight", "wizard_phase_preflight"),
    ("telegram_check", "wizard_phase_telegram_check"),
    ("upload_files", "wizard_phase_upload_files"),
    ("bootstrap", "wizard_phase_bootstrap"),
    ("install_apply", "wizard_phase_install_apply"),
    ("verify_services", "wizard_phase_verify_services"),
)


@dataclass(slots=True)
class MasterDeployResult:
    """Summary values collected after successful Master Node deployment."""

    preflight: PreflightResult
    control_panel_url: str
    grafana_url: str
    control_panel_token: str
    grafana_admin_user: str
    grafana_admin_password: str
    monitored_services: str
    caddy_snippet_path: str
    service_statuses: dict[str, str]
    telegram_notify_warning: str = ""


def _format_shell_env_value(value: str) -> str:
    return "'" + value.replace("'", "'\"'\"'") + "'"


def _build_remote_apply_env(
    config: WizardConfig,
    preflight: PreflightResult,
    install_dir: str,
) -> str:
    if preflight.vpn_ip == "0.0.0.0":
        raise ValueError("Refusing to bind Master services to 0.0.0.0")

    chats = parse_chat_ids(config.telegram_allowed_chat_ids)
    admin_id = (
        preflight.existing_env.get("TELEGRAM_ADMIN_ID", "").strip()
        or (chats[0] if chats else "")
    )
    bot_lang = config.bot_lang.strip().lower() or "ru"

    pairs: list[tuple[str, str]] = [
        ("INSTALL_DIR", install_dir),
        ("VPN_INTERFACE", preflight.vpn_interface),
        ("VPN_IP", preflight.vpn_ip),
        ("CONTROL_PANEL_HOST", preflight.vpn_ip),
        ("DEFAULT_LANG", bot_lang),
        ("BOT_LANG", bot_lang),
        ("MONITORED_SERVICES", config.monitored_services.strip()),
        ("TELEGRAM_BOT_TOKEN", config.telegram_bot_token.strip()),
        ("TELEGRAM_ALLOWED_CHAT_IDS", ",".join(chats)),
        ("TELEGRAM_ADMIN_ID", admin_id),
        ("GRAFANA_ADMIN_PASSWORD", config.grafana_admin_password),
    ]

    for key, port_val in preflight.preserved_ports.items():
        pairs.append((key, port_val))

    existing_token = preflight.existing_env.get("CONTROL_PANEL_TOKEN", "").strip()
    if existing_token and existing_token != "change_me_control_panel_token":
        pairs.append(("CONTROL_PANEL_TOKEN", existing_token))

    return "\n".join(f"{k}={_format_shell_env_value(v)}" for k, v in pairs) + "\n"


def _upsert_env_keys(env_text: str, updates: dict[str, str]) -> str:
    lines = env_text.splitlines()
    seen: set[str] = set()
    updated_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in updates:
                updated_lines.append(f"{key}={updates[key]}")
                seen.add(key)
                continue
        updated_lines.append(line)

    for key, val in updates.items():
        if key not in seen:
            updated_lines.append(f"{key}={val}")

    return "\n".join(updated_lines) + "\n"


def run_master_pipeline(
    config: WizardConfig,
    tr: Translator,
    tracker: PhaseTracker,
) -> MasterDeployResult:
    """Execute the full 7-phase Master Node installation/upgrade pipeline."""
    install_dir = config.install_dir.rstrip("/") or "/opt/visibility-hub"
    env_path = posixpath.join(install_dir, ".env")

    ssh = SSHClientWrapper(
        config.master_ssh,
        tr,
        log_fn=tracker.logger.log,
    )
    try:
        # Phase 1: SSH connect
        connect_ssh_in_phase(ssh, "ssh_connect", tr, tracker)

        # Phase 2: Pre-Flight inspection
        preflight: PreflightResult = tracker.run_phase(
            "preflight",
            lambda: run_preflight(
                ssh,
                install_dir=install_dir,
                preferred_vpn_interface=config.vpn_interface,
                tr=tr,
                on_line=tracker.push_output,
                check_existing_env=True,
            ),
            detail_fn=lambda pf: (
                tr.t("wizard_preflight_mode_upgrade")
                if pf.is_upgrade
                else tr.t("wizard_preflight_mode_fresh")
            ),
        )

        # Phase 3: Telegram Bot API test (before any writes to server)
        tracker.start_phase("telegram_check")
        tg_res = check_telegram(
            config.telegram_bot_token,
            config.telegram_allowed_chat_ids,
            tr,
        )
        tracker.push_output(tg_res.message)
        if not tg_res.ok:
            tracker.fail_phase("telegram_check", tg_res.message)
            raise RuntimeError(tg_res.message)
        tracker.succeed_phase("telegram_check", tg_res.message)

        # Phase 4: SFTP upload server/, locales/, .env.example
        def _upload_assets() -> int:
            total = 0
            total += ssh.upload_directory(
                get_server_dir(),
                posixpath.join(install_dir, "server"),
                on_line=tracker.push_output,
                sudo=True,
            )
            total += ssh.upload_directory(
                get_locales_dir(),
                posixpath.join(install_dir, "locales"),
                on_line=tracker.push_output,
                sudo=True,
            )
            env_example = get_env_example_path()
            if env_example.is_file():
                ssh.upload_file(
                    env_example,
                    posixpath.join(install_dir, ".env.example"),
                    mode=0o644,
                    normalize_lf=True,
                    sudo=True,
                )
                total += 1
            return total

        tracker.run_phase(
            "upload_files",
            _upload_assets,
            detail_fn=lambda count: f"{count} files",
        )

        # Phase 5: bootstrap_vds.sh + node_exporter binary
        def _bootstrap() -> None:
            if preflight.arch != "x86_64":
                raise RuntimeError(tr.t("wizard_master_unsupported_arch", arch=preflight.arch))
            bootstrap_script = posixpath.join(install_dir, "server", "deploy", "bootstrap_vds.sh")
            cmd = f"INSTALL_DIR={shlex.quote(install_dir)} bash {shlex.quote(bootstrap_script)}"
            ssh.run_stream(
                cmd,
                on_line=tracker.push_output,
                sudo=True,
                check=True,
                log_label=f"bash {bootstrap_script}",
            )
            ensure_node_exporter_binary(
                ssh,
                preflight.arch,
                config.worker_node_exporter_version,
                tr,
                on_line=tracker.push_output,
            )

        tracker.run_phase("bootstrap", _bootstrap)

        # Phase 6: install_visibility_hub.sh --apply
        def _install_apply() -> None:
            if preflight.is_upgrade:
                tracker.log_event(tr.t("wizard_master_stopping_for_upgrade"))
                quoted_svcs = " ".join(shlex.quote(s) for s in VHUB_SERVICES)
                ssh.run_stream(
                    f"systemctl stop {quoted_svcs} 2>/dev/null || true",
                    sudo=True,
                    check=False,
                    on_line=tracker.push_output,
                    log_label="stop existing vhub services before port allocation",
                )

            apply_env_text = _build_remote_apply_env(config, preflight, install_dir)
            tmp_env_path = f"/tmp/.vhub_apply_{uuid.uuid4().hex}.env"
            install_script = posixpath.join(
                install_dir, "server", "deploy", "install_visibility_hub.sh"
            )
            ssh.write_remote_file(tmp_env_path, apply_env_text, mode=0o600, sudo=True)

            apply_cmd = "\n".join(
                [
                    "set -euo pipefail",
                    f"trap 'rm -f {shlex.quote(tmp_env_path)}' EXIT",
                    "set -a",
                    f"source {shlex.quote(tmp_env_path)}",
                    "set +a",
                    f"bash {shlex.quote(install_script)} --apply",
                    'if command -v grafana-cli >/dev/null 2>&1; then',
                    '  grafana-cli admin reset-admin-password "${GRAFANA_ADMIN_PASSWORD}" >/dev/null 2>&1 || echo "__GF_PW_WARN__"',
                    'elif command -v grafana >/dev/null 2>&1; then',
                    '  grafana cli admin reset-admin-password "${GRAFANA_ADMIN_PASSWORD}" >/dev/null 2>&1 || echo "__GF_PW_WARN__"',
                    "fi",
                ]
            )
            res = ssh.run_stream(
                apply_cmd,
                on_line=lambda ln: (
                    tracker.push_output(tr.t("wizard_master_grafana_pw_warn"))
                    if ln.strip() == "__GF_PW_WARN__"
                    else tracker.push_output(ln)
                ),
                sudo=True,
                check=True,
                log_label=f"bash {install_script} --apply",
            )
            _ = res

            # Preserve APP_SERVICE_NAME and any custom GRAFANA_URL in .env
            updates: dict[str, str] = {}
            if config.app_service_name.strip():
                updates["APP_SERVICE_NAME"] = config.app_service_name.strip()
            existing_gf_url = preflight.existing_env.get("GRAFANA_URL", "").strip()
            if existing_gf_url:
                updates["GRAFANA_URL"] = existing_gf_url

            if updates:
                current_env = ssh.read_remote_file(env_path, sudo=True)
                if current_env is not None:
                    merged_env = _upsert_env_keys(current_env, updates)
                    ssh.write_remote_file(env_path, merged_env, mode=0o600, sudo=True)
                    ssh.run_stream(
                        f"chown visibility-hub:visibility-hub {shlex.quote(env_path)} && systemctl restart vhub-control-panel",
                        sudo=True,
                        check=True,
                        on_line=tracker.push_output,
                        log_label="update APP_SERVICE_NAME and restart vhub-control-panel",
                    )

        tracker.run_phase("install_apply", _install_apply)

        # Phase 7: Verify all 6 services active and read final credentials
        def _verify() -> MasterDeployResult:
            statuses = wait_for_services_active(ssh, VHUB_SERVICES, retries=6, delay_s=2.0)
            failed = [svc for svc, state in statuses.items() if state != "active"]
            if failed:
                for svc in failed:
                    ssh.run_stream(
                        f"journalctl -u {shlex.quote(svc)} -n 15 --no-pager || true",
                        on_line=tracker.push_output,
                        sudo=True,
                        check=False,
                        log_label=f"journalctl {svc}",
                    )
                raise RuntimeError(
                    tr.t("wizard_master_services_failed", services=", ".join(failed))
                )

            final_env_text = ssh.read_remote_file(env_path, sudo=True) or ""
            final_env = parse_dotenv_text(final_env_text)

            cp_host = (final_env.get("CONTROL_PANEL_HOST") or "").strip() or preflight.vpn_ip
            cp_port = (final_env.get("CONTROL_PANEL_PORT") or "").strip() or "8080"
            cp_token = final_env.get("CONTROL_PANEL_TOKEN") or ""
            gf_port = (final_env.get("GRAFANA_PORT") or "").strip() or "3000"
            gf_user = final_env.get("GRAFANA_ADMIN_USER") or "admin"
            gf_pw = final_env.get("GRAFANA_ADMIN_PASSWORD") or config.grafana_admin_password
            control_panel_url = f"http://{cp_host}:{cp_port}"
            grafana_url = f"http://{cp_host}:{gf_port}"
            monitored = final_env.get("MONITORED_SERVICES") or config.monitored_services.strip()

            if cp_token:
                tracker.logger.add_secrets([cp_token])

            tg_notify_warning = ""
            tg_token = (final_env.get("TELEGRAM_BOT_TOKEN") or config.telegram_bot_token).strip()
            tg_chat_ids = (
                final_env.get("TELEGRAM_ALLOWED_CHAT_IDS") or config.telegram_allowed_chat_ids
            ).strip()
            if tg_token and tg_chat_ids:
                notify_text = tr.t(
                    "wizard_tg_deploy_success_message",
                    grafana_url=grafana_url,
                    control_panel_url=control_panel_url,
                )
                try:
                    notify_res = send_telegram_messages(
                        bot_token=tg_token,
                        allowed_chat_ids=tg_chat_ids,
                        text=notify_text,
                        tr=tr,
                    )
                    if notify_res.ok:
                        tracker.log_event(
                            tr.t("wizard_tg_deploy_notify_ok", count=notify_res.sent_count)
                        )
                    else:
                        tg_notify_warning = tr.t(
                            "wizard_tg_deploy_notify_warn",
                            error=notify_res.message,
                        )
                        tracker.log_event(tg_notify_warning)
                        tracker.push_output(tg_notify_warning)
                except Exception as exc:
                    safe_err = tracker.logger.mask(str(exc))
                    tg_notify_warning = tr.t(
                        "wizard_tg_deploy_notify_warn",
                        error=safe_err,
                    )
                    tracker.log_event(tg_notify_warning)
                    tracker.push_output(tg_notify_warning)

            return MasterDeployResult(
                preflight=preflight,
                control_panel_url=control_panel_url,
                grafana_url=grafana_url,
                control_panel_token=cp_token,
                grafana_admin_user=gf_user,
                grafana_admin_password=gf_pw,
                monitored_services=monitored,
                caddy_snippet_path=posixpath.join(
                    install_dir, "server", "deploy", "rendered", "Caddyfile.snippet"
                ),
                service_statuses=statuses,
                telegram_notify_warning=tg_notify_warning,
            )

        return tracker.run_phase(
            "verify_services",
            _verify,
            detail_fn=lambda _res: tr.t("wizard_master_detail_count"),
        )
    finally:
        ssh.close()
