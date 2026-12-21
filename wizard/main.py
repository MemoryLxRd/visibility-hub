# SPDX-License-Identifier: MIT
# Copyright (c) 2026 MemoryLxRd

"""CLI entry point supporting Interactive Mode and Silent Mode."""

from __future__ import annotations

import argparse
import os
import re
import sys
import traceback
from pathlib import Path
from typing import Callable

# Ensure repository root is importable when running `python wizard/main.py` directly.
if not getattr(sys, "frozen", False):
    _REPO_ROOT = str(Path(__file__).resolve().parent.parent)
    if _REPO_ROOT not in sys.path:
        sys.path.insert(0, _REPO_ROOT)

from rich.console import Console
from rich.prompt import Prompt

from wizard.config import (
    WizardConfig,
    collect_secrets,
    load_config_from_env,
    save_config_to_env,
    validate_config,
)
from wizard.i18n import SUPPORTED_LANGS, Translator, normalize_lang
from wizard.paths import get_default_config_path, get_log_file_path, resolve_config_path
from wizard.ssh_client import SSHAuthError, SSHClientWrapper
from wizard.steps.master import MASTER_PHASES, run_master_pipeline
from wizard.steps.preflight import PreflightResult, run_preflight
from wizard.steps.status import STATUS_PHASES, run_status_pipeline
from wizard.steps.telegram_check import check_telegram
from wizard.steps.uninstall import UNINSTALL_PHASES, run_uninstall_pipeline
from wizard.steps.worker import WORKER_PHASES, run_worker_pipeline
from wizard.ui import (
    PhaseTracker,
    RunLogger,
    make_console,
    print_banner,
    print_errors,
    print_master_summary,
    print_status_report,
    print_uninstall_summary,
    print_worker_summary,
)

_TG_TOKEN_RE = re.compile(r"^\d+:[A-Za-z0-9_-]{20,}$")
_NODE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
_POSIX_PATH_RE = re.compile(r"^/[A-Za-z0-9._/-]+$")
_MAX_SSH_AUTH_ATTEMPTS = 3


def _extract_early_lang(argv: list[str]) -> str:
    for idx, arg in enumerate(argv):
        if arg.startswith("--lang="):
            return normalize_lang(arg.split("=", 1)[1])
        if arg == "--lang" and idx + 1 < len(argv):
            return normalize_lang(argv[idx + 1])
    return "ru"


def _build_parser(tr: Translator) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="visibility-hub-wizard",
        description=tr.t("wizard_cli_description"),
    )
    parser.add_argument(
        "--silent",
        action="store_true",
        help=tr.t("wizard_cli_opt_silent"),
    )
    parser.add_argument(
        "--config",
        default=None,
        help=tr.t("wizard_cli_opt_config"),
    )
    parser.add_argument(
        "--mode",
        choices=("master", "status", "uninstall"),
        default="master",
        help=tr.t("wizard_cli_opt_mode"),
    )
    parser.add_argument(
        "--lang",
        choices=SUPPORTED_LANGS,
        default=None,
        help=tr.t("wizard_cli_opt_lang"),
    )
    parser.add_argument(
        "--confirm-remove",
        action="store_true",
        help=tr.t("wizard_cli_opt_confirm_remove"),
    )
    return parser


def _ask_yes_no(console: Console, tr: Translator, prompt_text: str, default_yes: bool = True) -> bool:
    default_tok = "y" if default_yes else "n"
    raw = Prompt.ask(prompt_text, default=default_tok, console=console).strip().lower()
    return raw in tr.yes_tokens()


def _ask_validated(
    console: Console,
    tr: Translator,
    prompt_text: str,
    *,
    default: str = "",
    password: bool = False,
    allow_empty: bool = False,
    validator: Callable[[str], str | None] | None = None,
) -> str:
    while True:
        val = Prompt.ask(
            prompt_text,
            default=default if default else ...,
            password=password,
            show_default=not password,
            console=console,
        )
        cleaned = val if password else val.strip()
        if not cleaned and not allow_empty:
            console.print(f"[red]{tr.t('wizard_prompt_nonempty')}[/red]")
            continue
        if validator is not None:
            err = validator(cleaned)
            if err:
                console.print(f"[red]{err}[/red]")
                continue
        return cleaned


def _ask_port(console: Console, tr: Translator, prompt_text: str, field: str, default: int) -> int:
    def _check(raw: str) -> str | None:
        if not raw.isdigit() or not (1 <= int(raw) <= 65535):
            return tr.t("wizard_err_port_range", field=field, value=raw)
        return None

    res = _ask_validated(console, tr, prompt_text, default=str(default), validator=_check)
    return int(res)


def _pause_prompt(console: Console, tr: Translator, key: str) -> None:
    """Wait for Enter so interactive console/exe windows stay readable."""
    try:
        input(f"\n{tr.t(key)}")
    except (EOFError, KeyboardInterrupt):
        console.print()


def _detect_default_ssh_key_path() -> str:
    """Return the first existing standard SSH private key path for the current user."""
    for candidate in ("~/.ssh/id_ed25519", "~/.ssh/id_rsa"):
        expanded = os.path.expanduser(candidate)
        if os.path.isfile(expanded):
            return expanded
    return ""


def _prompt_ssh_auth_credentials(
    console: Console,
    tr: Translator,
    *,
    user: str,
    key_path_default: str,
    key_field: str,
    key_passphrase_default: str,
    password_default: str,
    sudo_password_default: str,
) -> tuple[str, str, str, str]:
    """Prompt SSH authentication method (key/passphrase or password) and optional sudo password."""
    default_auth = "password" if (password_default and not key_path_default) else "key"
    auth_method = _ask_validated(
        console,
        tr,
        tr.t("wizard_prompt_auth_method"),
        default=default_auth,
        validator=lambda v: None if v.lower() in {"key", "password"} else tr.t("wizard_prompt_invalid_choice"),
    ).lower()

    key_path = ""
    key_passphrase = ""
    password = ""
    if auth_method == "key":
        def _validate_key(p: str) -> str | None:
            expanded = Path(p).expanduser()
            if not expanded.is_file():
                return tr.t("wizard_err_ssh_key_not_found", field=key_field, path=p)
            return None

        effective_key_default = key_path_default or _detect_default_ssh_key_path()
        key_path = _ask_validated(
            console,
            tr,
            tr.t("wizard_prompt_ssh_key_path"),
            default=effective_key_default,
            validator=_validate_key,
        )
        key_passphrase = Prompt.ask(
            tr.t("wizard_prompt_ssh_key_passphrase"),
            default=key_passphrase_default,
            password=True,
            show_default=False,
            console=console,
        )
    else:
        password = _ask_validated(
            console,
            tr,
            tr.t("wizard_prompt_vds_password"),
            default=password_default,
            password=True,
        )

    sudo_password = sudo_password_default
    if user != "root":
        sudo_password = Prompt.ask(
            tr.t("wizard_prompt_sudo_password"),
            default=sudo_password_default,
            password=True,
            show_default=False,
            console=console,
        )

    return key_path, key_passphrase, password, sudo_password


def _reprompt_ssh_auth_for_host(
    console: Console,
    tr: Translator,
    config: WizardConfig,
    failed_host: str,
) -> None:
    """Re-prompt SSH credentials on the matching Master or Worker config section."""
    is_worker = bool(config.worker_host.strip()) and failed_host == config.worker_host.strip()
    if is_worker:
        (
            config.worker_ssh_key_path,
            config.worker_ssh_key_passphrase,
            config.worker_password,
            config.worker_sudo_password,
        ) = _prompt_ssh_auth_credentials(
            console,
            tr,
            user=config.worker_user,
            key_path_default=config.worker_ssh_key_path,
            key_field="WORKER_SSH_KEY_PATH",
            key_passphrase_default="",
            password_default="",
            sudo_password_default=config.worker_sudo_password,
        )
    else:
        (
            config.ssh_key_path,
            config.ssh_key_passphrase,
            config.vds_password,
            config.sudo_password,
        ) = _prompt_ssh_auth_credentials(
            console,
            tr,
            user=config.vds_user,
            key_path_default=config.ssh_key_path,
            key_field="SSH_KEY_PATH",
            key_passphrase_default="",
            password_default="",
            sudo_password_default=config.sudo_password,
        )


def _handle_ssh_auth_retry(
    console: Console,
    tr: Translator,
    config: WizardConfig,
    exc: SSHAuthError,
    attempt: int,
) -> bool:
    """Show auth failure, offer up to _MAX_SSH_AUTH_ATTEMPTS retries, and re-prompt."""
    target_label = (
        tr.t("wizard_target_worker")
        if (config.worker_host.strip() and exc.host == config.worker_host.strip())
        else tr.t("wizard_target_master")
    )
    console.print(f"\n[bold red]{exc}[/bold red]")
    remaining = _MAX_SSH_AUTH_ATTEMPTS - attempt
    if remaining <= 0:
        console.print(f"[red]{tr.t('wizard_ssh_auth_exhausted')}[/red]")
        return False
    console.print(
        f"[yellow]{tr.t('wizard_ssh_auth_retry_msg', target=target_label, remaining=remaining)}[/yellow]"
    )
    if not _ask_yes_no(console, tr, tr.t("wizard_ssh_auth_retry_prompt"), default_yes=True):
        return False
    _reprompt_ssh_auth_for_host(console, tr, config, exc.host)
    return True


def _log_unhandled_error(
    console: Console,
    tr: Translator,
    config: WizardConfig,
    exc: Exception,
) -> None:
    """Write masked traceback to wizard_run.log and print error summary to console."""
    logger = RunLogger(log_path=get_log_file_path(), secrets=collect_secrets(config))
    try:
        tb_text = traceback.format_exc()
        logger.log(f"[ERROR] {exc}\n{tb_text}")
        safe_err = logger.mask(str(exc))
    finally:
        logger.close()
    console.print(f"\n[bold red]{tr.t('wizard_unexpected_error', error=safe_err)}[/bold red]")
    console.print(f"[dim]{tr.t('wizard_log_saved_hint', path=str(logger.log_path))}[/dim]")


def _prompt_ssh_section(
    console: Console,
    tr: Translator,
    *,
    target_key: str,
    host_default: str,
    host_field: str,
    host_prompt_key: str,
    port_default: int,
    port_field: str,
    port_prompt_key: str,
    user_default: str,
    user_field: str,
    user_prompt_key: str,
    key_path_default: str,
    key_field: str,
    key_passphrase_default: str,
    password_default: str,
    sudo_password_default: str,
    host_validator: Callable[[str], str | None] | None = None,
) -> tuple[str, int, str, str, str, str, str]:
    console.print()
    console.rule(f"[bold cyan]{tr.t('wizard_section_ssh', target=tr.t(target_key))}[/bold cyan]")

    def _validate_host(v: str) -> str | None:
        if v == "0.0.0.0":
            return tr.t("wizard_err_bind_all_forbidden", field=host_field)
        if host_validator is not None:
            return host_validator(v)
        return None

    host = _ask_validated(
        console,
        tr,
        tr.t(host_prompt_key),
        default=host_default,
        validator=_validate_host,
    )
    port = _ask_port(console, tr, tr.t(port_prompt_key), port_field, port_default)
    user = _ask_validated(console, tr, tr.t(user_prompt_key), default=user_default or "root")

    key_path, key_passphrase, password, sudo_password = _prompt_ssh_auth_credentials(
        console,
        tr,
        user=user,
        key_path_default=key_path_default,
        key_field=key_field,
        key_passphrase_default=key_passphrase_default,
        password_default=password_default,
        sudo_password_default=sudo_password_default,
    )

    return host, port, user, key_path, key_passphrase, password, sudo_password


def _select_discovered_services(
    console: Console,
    tr: Translator,
    discovered: list[str],
    default_csv: str,
) -> str:
    if not discovered:
        console.print(f"[dim]{tr.t('wizard_discovered_services_none')}[/dim]")
        return default_csv

    console.print(f"\n[bold]{tr.t('wizard_discovered_services_title')}[/bold]")
    for idx, svc in enumerate(discovered, start=1):
        console.print(f"  {idx}) {svc}")

    raw = Prompt.ask(
        tr.t("wizard_prompt_monitored_services"),
        default=default_csv,
        console=console,
    ).strip()
    if not raw:
        return ""
    if raw.lower() == "all":
        return ",".join(discovered)

    picked: list[str] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        if token.isdigit():
            num = int(token)
            if 1 <= num <= len(discovered):
                svc_name = discovered[num - 1]
                if svc_name not in picked:
                    picked.append(svc_name)
        else:
            cleaned = token[:-8] if token.endswith(".service") else token
            if cleaned and cleaned not in picked:
                picked.append(cleaned)
    return ",".join(picked)


def _execute_pipeline(
    mode: str,
    config: WizardConfig,
    tr: Translator,
    console: Console,
    *,
    reraise_auth: bool = False,
    resolve_vpn_conflict: Callable[[str, str, PhaseTracker], str | None] | None = None,
    uninstall_scope: str = "master",
    remove_grafana: bool = False,
) -> int:
    logger = RunLogger(log_path=get_log_file_path(), secrets=collect_secrets(config))
    try:
        if mode == "master":
            with PhaseTracker(console, tr, "wizard_panel_title_master", MASTER_PHASES, logger) as tracker:
                result = run_master_pipeline(config, tr, tracker)
            print_master_summary(console, tr, result)
        elif mode == "worker":
            with PhaseTracker(console, tr, "wizard_panel_title_worker", WORKER_PHASES, logger) as tracker:
                result_w = run_worker_pipeline(
                    config,
                    tr,
                    tracker,
                    resolve_vpn_conflict=resolve_vpn_conflict,
                )
            print_worker_summary(console, tr, result_w)
        elif mode == "uninstall":
            with PhaseTracker(console, tr, "wizard_panel_title_uninstall", UNINSTALL_PHASES, logger) as tracker:
                result_u = run_uninstall_pipeline(
                    config,
                    tr,
                    tracker,
                    scope=uninstall_scope,
                    remove_grafana=remove_grafana,
                )
            print_uninstall_summary(console, tr, result_u)
        else:
            with PhaseTracker(console, tr, "wizard_panel_title_status", STATUS_PHASES, logger) as tracker:
                report = run_status_pipeline(config, tr, tracker)
            print_status_report(console, tr, report)
        console.print(f"\n[dim]{tr.t('wizard_log_saved_hint', path=str(logger.log_path))}[/dim]")
        return 0
    except SSHAuthError as exc:
        logger.log(f"[AUTH ERROR] {exc}")
        if reraise_auth:
            raise
        console.print(f"\n[bold red]{logger.mask(str(exc))}[/bold red]")
        console.print(f"[dim]{tr.t('wizard_log_saved_hint', path=str(logger.log_path))}[/dim]")
        return 1
    except Exception as exc:
        logger.log(f"[ERROR] {exc}\n{traceback.format_exc()}")
        console.print(
            f"\n[bold red]{tr.t('wizard_unexpected_error', error=logger.mask(str(exc)))}[/bold red]"
        )
        console.print(f"[dim]{tr.t('wizard_log_saved_hint', path=str(logger.log_path))}[/dim]")
        return 1
    finally:
        logger.close()


def _execute_with_auth_retry(
    mode: str,
    config: WizardConfig,
    tr: Translator,
    console: Console,
    *,
    resolve_vpn_conflict: Callable[[str, str, PhaseTracker], str | None] | None = None,
    uninstall_scope: str = "master",
    remove_grafana: bool = False,
) -> int:
    """Run pipeline interactively with up to _MAX_SSH_AUTH_ATTEMPTS retries on SSHAuthError."""
    for attempt in range(1, _MAX_SSH_AUTH_ATTEMPTS + 1):
        try:
            return _execute_pipeline(
                mode,
                config,
                tr,
                console,
                reraise_auth=True,
                resolve_vpn_conflict=resolve_vpn_conflict,
                uninstall_scope=uninstall_scope,
                remove_grafana=remove_grafana,
            )
        except SSHAuthError as exc:
            if not _handle_ssh_auth_retry(console, tr, config, exc, attempt):
                return 1
    return 1


def _run_silent(
    mode: str,
    config_path: Path,
    lang_override: str | None,
    tr: Translator,
    console: Console,
    *,
    confirm_remove: bool = False,
) -> int:
    if not config_path.is_file():
        print_errors(
            console,
            tr,
            "wizard_validation_failed_title",
            [tr.t("wizard_err_config_not_found", path=str(config_path))],
        )
        return 1

    config = load_config_from_env(config_path)
    effective_lang = normalize_lang(lang_override or config.bot_lang)
    tr.set_lang(effective_lang)
    print_banner(console, tr)

    if mode == "uninstall" and not confirm_remove:
        print_errors(
            console,
            tr,
            "wizard_validation_failed_title",
            [tr.t("wizard_err_uninstall_confirm_required")],
        )
        return 1

    errors = validate_config(config, mode, tr)
    if errors:
        print_errors(console, tr, "wizard_validation_failed_title", errors)
        return 1

    return _execute_pipeline(mode, config, tr, console)


def _offer_save_config(
    console: Console,
    tr: Translator,
    config: WizardConfig,
    save_path: Path,
) -> None:
    if _ask_yes_no(console, tr, tr.t("wizard_prompt_save_env", path=str(save_path)), default_yes=True):
        save_config_to_env(config, save_path)
        console.print(f"[green]{tr.t('wizard_env_saved', path=str(save_path))}[/green]")


def _interactive_master(
    console: Console,
    tr: Translator,
    config: WizardConfig,
    save_path: Path,
) -> int:
    (
        config.vds_host,
        config.vds_port,
        config.vds_user,
        config.ssh_key_path,
        config.ssh_key_passphrase,
        config.vds_password,
        config.sudo_password,
    ) = _prompt_ssh_section(
        console,
        tr,
        target_key="wizard_target_master",
        host_default=config.vds_host,
        host_field="VDS_HOST",
        host_prompt_key="wizard_prompt_vds_host",
        port_default=config.vds_port if 1 <= config.vds_port <= 65535 else 22,
        port_field="VDS_PORT",
        port_prompt_key="wizard_prompt_vds_port",
        user_default=config.vds_user,
        user_field="VDS_USER",
        user_prompt_key="wizard_prompt_vds_user",
        key_path_default=config.ssh_key_path,
        key_field="SSH_KEY_PATH",
        key_passphrase_default=config.ssh_key_passphrase,
        password_default=config.vds_password,
        sudo_password_default=config.sudo_password,
    )

    console.print()
    console.rule(f"[bold cyan]{tr.t('wizard_section_master_settings')}[/bold cyan]")

    config.install_dir = _ask_validated(
        console,
        tr,
        tr.t("wizard_prompt_install_dir"),
        default=config.install_dir or "/opt/visibility-hub",
        validator=lambda v: (
            None
            if (_POSIX_PATH_RE.match(v) and "//" not in v and "/../" not in v and not v.endswith("/.."))
            else tr.t("wizard_err_install_dir", value=v)
        ),
    )
    config.vpn_interface = Prompt.ask(
        tr.t("wizard_prompt_vpn_interface"),
        default=config.vpn_interface,
        console=console,
    ).strip()

    # Interactive Pre-Flight discovery for services and existing .env
    console.print(f"\n[cyan]{tr.t('wizard_interactive_preflight_running')}[/cyan]")
    preflight: PreflightResult | None = None
    for attempt in range(1, _MAX_SSH_AUTH_ATTEMPTS + 1):
        try:
            with SSHClientWrapper(config.master_ssh, tr) as ssh:
                preflight = run_preflight(
                    ssh,
                    install_dir=config.install_dir,
                    preferred_vpn_interface=config.vpn_interface,
                    tr=tr,
                    check_existing_env=True,
                )
            break
        except SSHAuthError as exc:
            if not _handle_ssh_auth_retry(console, tr, config, exc, attempt):
                return 1
        except Exception as exc:
            _log_unhandled_error(console, tr, config, exc)
            return 1
    if preflight is None:
        return 1

    if preflight.low_ram_warning:
        console.print(
            f"[yellow]{tr.t('wizard_preflight_low_ram_warn', free_mb=preflight.ram_available_mb, swap_mb=preflight.swap_free_mb)}[/yellow]"
        )
    if preflight.vpn_fallback_used:
        console.print(f"[yellow]{tr.t('wizard_preflight_vpn_fallback_warn')}[/yellow]")
    if preflight.is_upgrade:
        console.print(
            f"[green]{tr.t('wizard_preflight_upgrade_prompt', env_path=preflight.env_path)}[/green]"
        )
        ex = preflight.existing_env
        if not config.telegram_bot_token and ex.get("TELEGRAM_BOT_TOKEN"):
            config.telegram_bot_token = ex["TELEGRAM_BOT_TOKEN"]
        if not config.telegram_allowed_chat_ids and ex.get("TELEGRAM_ALLOWED_CHAT_IDS"):
            config.telegram_allowed_chat_ids = ex["TELEGRAM_ALLOWED_CHAT_IDS"]
        if not config.grafana_admin_password and ex.get("GRAFANA_ADMIN_PASSWORD"):
            config.grafana_admin_password = ex["GRAFANA_ADMIN_PASSWORD"]
        if not config.monitored_services and ex.get("MONITORED_SERVICES"):
            config.monitored_services = ex["MONITORED_SERVICES"]
        if ex.get("APP_SERVICE_NAME"):
            config.app_service_name = ex["APP_SERVICE_NAME"]

    config.monitored_services = _select_discovered_services(
        console,
        tr,
        preflight.discovered_services,
        config.monitored_services,
    )
    config.app_service_name = Prompt.ask(
        tr.t("wizard_prompt_app_service"),
        default=config.app_service_name or "app.service",
        console=console,
    ).strip()

    config.bot_lang = _ask_validated(
        console,
        tr,
        tr.t("wizard_prompt_bot_lang"),
        default=normalize_lang(config.bot_lang or tr.lang),
        validator=lambda v: None if v.lower() in SUPPORTED_LANGS else tr.t("wizard_err_bot_lang_invalid", value=v),
    ).lower()

    while True:
        default_token = (
            ""
            if config.telegram_bot_token == "your_bot_token_here"
            else config.telegram_bot_token
        )
        config.telegram_bot_token = _ask_validated(
            console,
            tr,
            tr.t("wizard_prompt_tg_token"),
            default=default_token,
            password=False,
            validator=lambda v: (
                None
                if (_TG_TOKEN_RE.match(v.strip()) and v.strip() != "your_bot_token_here")
                else tr.t("wizard_err_tg_token_invalid")
            ),
        )
        config.telegram_allowed_chat_ids = _ask_validated(
            console,
            tr,
            tr.t("wizard_prompt_tg_chat_ids"),
            default=config.telegram_allowed_chat_ids,
            validator=lambda v: (
                None
                if (
                    [c.strip() for c in v.split(",") if c.strip()]
                    and all(c.strip().lstrip("-").isdigit() for c in v.split(",") if c.strip())
                )
                else tr.t("wizard_err_tg_chat_ids_invalid")
            ),
        )
        tg_res = check_telegram(config.telegram_bot_token, config.telegram_allowed_chat_ids, tr)
        if tg_res.ok:
            console.print(f"[green]{tg_res.message}[/green]")
            break
        console.print(f"[red]{tg_res.message}[/red]")
        if not _ask_yes_no(console, tr, tr.t("wizard_interactive_tg_retry"), default_yes=True):
            return 1

    default_gf_pw = (
        ""
        if config.grafana_admin_password == "change_me_strong_password"
        else config.grafana_admin_password
    )
    config.grafana_admin_password = _ask_validated(
        console,
        tr,
        tr.t("wizard_prompt_grafana_password"),
        default=default_gf_pw,
        password=True,
        validator=lambda v: (
            None
            if (len(v.strip()) >= 8 and v.strip().lower() not in {"change_me_strong_password", "changeme", "admin"})
            else tr.t("wizard_err_grafana_password")
        ),
    )

    errors = validate_config(config, "master", tr)
    if errors:
        print_errors(console, tr, "wizard_validation_failed_title", errors)
        return 1

    _offer_save_config(console, tr, config, save_path)
    if not _ask_yes_no(console, tr, tr.t("wizard_prompt_confirm_deploy", host=config.vds_host), default_yes=True):
        console.print(f"[yellow]{tr.t('wizard_cancelled')}[/yellow]")
        return 0

    return _execute_with_auth_retry("master", config, tr, console)


def _interactive_worker(
    console: Console,
    tr: Translator,
    config: WizardConfig,
    save_path: Path,
) -> int:
    (
        config.worker_host,
        config.worker_port,
        config.worker_user,
        config.worker_ssh_key_path,
        config.worker_ssh_key_passphrase,
        config.worker_password,
        config.worker_sudo_password,
    ) = _prompt_ssh_section(
        console,
        tr,
        target_key="wizard_target_worker",
        host_default=config.worker_host,
        host_field="WORKER_HOST",
        host_prompt_key="wizard_prompt_worker_host",
        port_default=config.worker_port if 1 <= config.worker_port <= 65535 else 22,
        port_field="WORKER_PORT",
        port_prompt_key="wizard_prompt_worker_port",
        user_default=config.worker_user,
        user_field="WORKER_USER",
        user_prompt_key="wizard_prompt_worker_user",
        key_path_default=config.worker_ssh_key_path,
        key_field="WORKER_SSH_KEY_PATH",
        key_passphrase_default=config.worker_ssh_key_passphrase,
        password_default=config.worker_password,
        sudo_password_default=config.worker_sudo_password,
    )

    console.print()
    console.rule(f"[bold cyan]{tr.t('wizard_section_worker_settings')}[/bold cyan]")

    config.worker_vpn_interface = Prompt.ask(
        tr.t("wizard_prompt_worker_vpn_iface"),
        default=config.worker_vpn_interface,
        console=console,
    ).strip()
    config.worker_node_name = _ask_validated(
        console,
        tr,
        tr.t("wizard_prompt_worker_node_name"),
        default=config.worker_node_name or "worker-1",
        validator=lambda v: (
            None
            if _NODE_NAME_RE.match(v)
            else tr.t("wizard_err_worker_node_name", value=v)
        ),
    )
    config.worker_node_exporter_port = _ask_port(
        console,
        tr,
        tr.t("wizard_prompt_worker_exporter_port"),
        "WORKER_NODE_EXPORTER_PORT",
        config.worker_node_exporter_port if 1 <= config.worker_node_exporter_port <= 65535 else 9100,
    )
    config.worker_monitored_services = Prompt.ask(
        tr.t("wizard_prompt_worker_monitored_services"),
        default=config.worker_monitored_services,
        console=console,
    ).strip()

    if _ask_yes_no(
        console,
        tr,
        tr.t("wizard_prompt_register_on_master"),
        default_yes=True,
    ):
        master_default = (
            ""
            if config.vds_host.strip().lower() == config.worker_host.strip().lower()
            else config.vds_host
        )
        (
            config.vds_host,
            config.vds_port,
            config.vds_user,
            config.ssh_key_path,
            config.ssh_key_passphrase,
            config.vds_password,
            config.sudo_password,
        ) = _prompt_ssh_section(
            console,
            tr,
            target_key="wizard_target_master",
            host_default=master_default,
            host_field="VDS_HOST",
            host_prompt_key="wizard_prompt_vds_host",
            port_default=config.vds_port if 1 <= config.vds_port <= 65535 else 22,
            port_field="VDS_PORT",
            port_prompt_key="wizard_prompt_vds_port",
            user_default=config.vds_user,
            user_field="VDS_USER",
            user_prompt_key="wizard_prompt_vds_user",
            key_path_default=config.ssh_key_path,
            key_field="SSH_KEY_PATH",
            key_passphrase_default=config.ssh_key_passphrase,
            password_default=config.vds_password,
            sudo_password_default=config.sudo_password,
            host_validator=lambda v: (
                tr.t("wizard_err_worker_same_host", host=v)
                if v.strip().lower() == config.worker_host.strip().lower()
                else None
            ),
        )
        config.install_dir = _ask_validated(
            console,
            tr,
            tr.t("wizard_prompt_install_dir"),
            default=config.install_dir or "/opt/visibility-hub",
            validator=lambda v: (
                None
                if (_POSIX_PATH_RE.match(v) and "//" not in v and "/../" not in v and not v.endswith("/.."))
                else tr.t("wizard_err_install_dir", value=v)
            ),
        )
    else:
        config.vds_host = ""

    errors = validate_config(config, "worker", tr)
    if errors:
        print_errors(console, tr, "wizard_validation_failed_title", errors)
        return 1

    _offer_save_config(console, tr, config, save_path)
    if not _ask_yes_no(console, tr, tr.t("wizard_prompt_confirm_deploy", host=config.worker_host), default_yes=True):
        console.print(f"[yellow]{tr.t('wizard_cancelled')}[/yellow]")
        return 0

    def _resolve_vpn_conflict(worker_ip: str, _master_ip: str, tracker: PhaseTracker) -> str | None:
        with tracker.paused():
            console.print(
                f"\n[bold yellow]{tr.t('wizard_worker_vpn_ip_conflict_warn', vpn_ip=worker_ip)}[/bold yellow]"
            )
            raw = Prompt.ask(
                tr.t("wizard_worker_vpn_conflict_prompt"),
                default="",
                console=console,
            ).strip()
            if not raw or raw == "0.0.0.0":
                return None
            return raw

    return _execute_with_auth_retry(
        "worker",
        config,
        tr,
        console,
        resolve_vpn_conflict=_resolve_vpn_conflict,
    )


def _interactive_status(
    console: Console,
    tr: Translator,
    config: WizardConfig,
) -> int:
    (
        config.vds_host,
        config.vds_port,
        config.vds_user,
        config.ssh_key_path,
        config.ssh_key_passphrase,
        config.vds_password,
        config.sudo_password,
    ) = _prompt_ssh_section(
        console,
        tr,
        target_key="wizard_target_master",
        host_default=config.vds_host,
        host_field="VDS_HOST",
        host_prompt_key="wizard_prompt_vds_host",
        port_default=config.vds_port if 1 <= config.vds_port <= 65535 else 22,
        port_field="VDS_PORT",
        port_prompt_key="wizard_prompt_vds_port",
        user_default=config.vds_user,
        user_field="VDS_USER",
        user_prompt_key="wizard_prompt_vds_user",
        key_path_default=config.ssh_key_path,
        key_field="SSH_KEY_PATH",
        key_passphrase_default=config.ssh_key_passphrase,
        password_default=config.vds_password,
        sudo_password_default=config.sudo_password,
    )
    config.install_dir = _ask_validated(
        console,
        tr,
        tr.t("wizard_prompt_install_dir"),
        default=config.install_dir or "/opt/visibility-hub",
        validator=lambda v: (
            None
            if (_POSIX_PATH_RE.match(v) and "//" not in v and "/../" not in v and not v.endswith("/.."))
            else tr.t("wizard_err_install_dir", value=v)
        ),
    )
    config.vpn_interface = Prompt.ask(
        tr.t("wizard_prompt_vpn_interface"),
        default=config.vpn_interface,
        console=console,
    ).strip()

    errors = validate_config(config, "status", tr)
    if errors:
        print_errors(console, tr, "wizard_validation_failed_title", errors)
        return 1

    return _execute_with_auth_retry("status", config, tr, console)


def _interactive_uninstall(
    console: Console,
    tr: Translator,
    config: WizardConfig,
) -> int:
    console.print()
    console.rule(f"[bold red]{tr.t('wizard_section_uninstall')}[/bold red]")

    (
        config.vds_host,
        config.vds_port,
        config.vds_user,
        config.ssh_key_path,
        config.ssh_key_passphrase,
        config.vds_password,
        config.sudo_password,
    ) = _prompt_ssh_section(
        console,
        tr,
        target_key="wizard_target_master",
        host_default=config.vds_host,
        host_field="VDS_HOST",
        host_prompt_key="wizard_prompt_vds_host",
        port_default=config.vds_port if 1 <= config.vds_port <= 65535 else 22,
        port_field="VDS_PORT",
        port_prompt_key="wizard_prompt_vds_port",
        user_default=config.vds_user,
        user_field="VDS_USER",
        user_prompt_key="wizard_prompt_vds_user",
        key_path_default=config.ssh_key_path,
        key_field="SSH_KEY_PATH",
        key_passphrase_default=config.ssh_key_passphrase,
        password_default=config.vds_password,
        sudo_password_default=config.sudo_password,
    )

    config.install_dir = _ask_validated(
        console,
        tr,
        tr.t("wizard_prompt_install_dir"),
        default=config.install_dir or "/opt/visibility-hub",
        validator=lambda v: (
            None
            if (_POSIX_PATH_RE.match(v) and "//" not in v and "/../" not in v and not v.endswith("/.."))
            else tr.t("wizard_err_install_dir", value=v)
        ),
    )

    remove_grafana = _ask_yes_no(
        console,
        tr,
        tr.t("wizard_uninstall_prompt_grafana"),
        default_yes=False,
    )

    console.print(f"\n[dim]{tr.t('wizard_uninstall_safety_note')}[/dim]")
    confirm_word = Prompt.ask(
        tr.t("wizard_uninstall_confirm_prompt"),
        default="",
        console=console,
    ).strip()
    if confirm_word != "REMOVE":
        console.print(f"[yellow]{tr.t('wizard_uninstall_confirm_mismatch')}[/yellow]")
        return 0

    return _execute_with_auth_retry(
        "uninstall",
        config,
        tr,
        console,
        uninstall_scope="master",
        remove_grafana=remove_grafana,
    )


def _run_interactive(
    config_path: Path,
    lang_override: str | None,
    tr: Translator,
    console: Console,
) -> int:
    if config_path.is_file():
        config = load_config_from_env(config_path)
        if not lang_override and config.bot_lang:
            tr.set_lang(config.bot_lang)
    else:
        config = WizardConfig(bot_lang=tr.lang)

    print_banner(console, tr)
    if config_path.is_file():
        console.print(f"[dim]{tr.t('wizard_loaded_defaults_hint', path=str(config_path))}[/dim]")

    save_target = config_path if config_path else get_default_config_path()

    while True:
        console.print()
        console.print(f"[bold]{tr.t('wizard_menu_title')}[/bold]")
        console.print(f"  {tr.t('wizard_menu_opt_1')}")
        console.print(f"  {tr.t('wizard_menu_opt_2')}")
        console.print(f"  {tr.t('wizard_menu_opt_3')}")
        console.print(f"  {tr.t('wizard_menu_opt_4')}")
        choice = Prompt.ask(tr.t("wizard_menu_prompt"), default="1", console=console).strip()

        if choice in {"1", "2", "3"}:
            try:
                if choice == "1":
                    _interactive_master(console, tr, config, save_target)
                elif choice == "2":
                    _interactive_status(console, tr, config)
                else:
                    _interactive_uninstall(console, tr, config)
            except KeyboardInterrupt:
                console.print(f"\n[yellow]{tr.t('wizard_cancelled')}[/yellow]")
            except Exception as exc:
                _log_unhandled_error(console, tr, config, exc)
            _pause_prompt(console, tr, "wizard_pause_return_menu")
            continue
        if choice == "4":
            console.print(tr.t("wizard_bye"))
            return 0
        console.print(f"[red]{tr.t('wizard_menu_invalid')}[/red]")


def main(argv: list[str] | None = None) -> int:
    """Entry point for Visibility Hub deployment wizard."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    early_lang = _extract_early_lang(raw_argv)
    tr = Translator(lang=early_lang)
    parser = _build_parser(tr)
    args = parser.parse_args(raw_argv)

    if args.lang:
        tr.set_lang(args.lang)

    console = make_console()
    config_path = resolve_config_path(args.config)

    try:
        if args.silent:
            return _run_silent(
                args.mode,
                config_path,
                args.lang,
                tr,
                console,
                confirm_remove=args.confirm_remove,
            )
        return _run_interactive(config_path, args.lang, tr, console)
    except KeyboardInterrupt:
        console.print(f"\n[yellow]{tr.t('wizard_cancelled')}[/yellow]")
        return 130


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except Exception as exc:
        early_lang = _extract_early_lang(sys.argv[1:])
        try:
            tr_err = Translator(lang=early_lang)
            err_msg = tr_err.t("wizard_fatal_error", error=str(exc))
            pause_msg = tr_err.t("wizard_pause_exit")
        except Exception:
            err_msg = f"Fatal error: {exc}"
            pause_msg = "Press Enter to exit..."
        print(f"\n{err_msg}", file=sys.stderr)
        traceback.print_exc()
        if "--silent" not in sys.argv[1:]:
            try:
                input(f"\n{pause_msg}")
            except (EOFError, KeyboardInterrupt):
                pass
        raise SystemExit(1)
