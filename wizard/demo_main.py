# SPDX-License-Identifier: MIT
# Copyright (c) 2026 MemoryLxRd

"""Offline Demo Mode for Visibility Hub Wizard v1 (screenshots & UI walkthroughs)."""

from __future__ import annotations

import argparse
import sys
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

if not getattr(sys, "frozen", False):
    _REPO_ROOT = str(Path(__file__).resolve().parent.parent)
    if _REPO_ROOT not in sys.path:
        sys.path.insert(0, _REPO_ROOT)

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table
from rich.text import Text

from wizard.i18n import SUPPORTED_LANGS, Translator, normalize_lang
from wizard.ui import (
    PhaseTracker,
    make_console,
    print_master_summary,
    print_uninstall_summary,
)

_DEMO_MASTER_PHASES: tuple[tuple[str, str], ...] = (
    ("ssh_connect", "wizard_phase_ssh_connect"),
    ("preflight", "wizard_phase_preflight"),
    ("telegram_check", "wizard_phase_telegram_check"),
    ("upload_files", "wizard_phase_upload_files"),
    ("bootstrap", "wizard_phase_bootstrap"),
    ("install_apply", "wizard_phase_install_apply"),
    ("verify_services", "wizard_phase_verify_services"),
)

_DEMO_STATUS_PHASES: tuple[tuple[str, str], ...] = (
    ("ssh_connect", "wizard_phase_ssh_connect"),
    ("status_collect", "wizard_phase_status_collect"),
)

_DEMO_UNINSTALL_PHASES: tuple[tuple[str, str], ...] = (
    ("ssh_connect", "wizard_phase_ssh_connect"),
    ("stop_services", "wizard_phase_uninstall_stop"),
    ("remove_files", "wizard_phase_uninstall_files"),
    ("remove_grafana", "wizard_phase_uninstall_grafana"),
    ("reload_systemd", "wizard_phase_uninstall_reload"),
)

_VHUB_SERVICES: tuple[str, ...] = (
    "vhub-node-exporter",
    "vhub-prometheus",
    "vhub-alertmanager",
    "vhub-control-panel",
    "vhub-telegram-bot",
    "grafana-server",
)


class DemoLogger:
    """In-memory no-op logger so Demo Mode never writes wizard_run.log."""

    log_path = Path("wizard_run.log")

    def log(self, _message: str) -> None:
        return None

    def mask(self, text: str) -> str:
        return text

    def add_secrets(self, _secrets: Any) -> None:
        return None

    def close(self) -> None:
        return None


@dataclass(slots=True)
class _DemoPreflight:
    os_name: str = "Ubuntu 24.04.1 LTS"
    os_id: str = "ubuntu"
    arch: str = "x86_64"
    ram_total_mb: int = 2048
    ram_available_mb: int = 1224
    swap_total_mb: int = 2048
    swap_free_mb: int = 2048
    low_ram_warning: bool = False
    interfaces: dict[str, str] = field(default_factory=lambda: {"amn0": "10.8.1.1"})
    vpn_interface: str = "amn0"
    vpn_ip: str = "10.8.1.1"
    vpn_fallback_used: bool = False
    listening_ports: list[int] = field(
        default_factory=lambda: [22, 80, 443, 3000, 8085, 8086, 9091, 9095, 9100]
    )
    discovered_services: list[str] = field(default_factory=lambda: ["app-api", "caddy"])
    env_path: str = "/opt/visibility-hub/.env"
    is_upgrade: bool = False
    vhub_service_statuses: dict[str, str] = field(
        default_factory=lambda: {svc: "active" for svc in _VHUB_SERVICES}
    )


@dataclass(slots=True)
class _DemoMasterResult:
    preflight: _DemoPreflight
    control_panel_url: str
    grafana_url: str
    control_panel_token: str
    grafana_admin_user: str
    grafana_admin_password: str
    monitored_services: str
    caddy_snippet_path: str
    service_statuses: dict[str, str]


@dataclass(slots=True)
class _DemoUninstallResult:
    scope: str
    host: str
    install_dir: str
    grafana_removed: bool


def _is_utf8_console(console: Console) -> bool:
    return (console.encoding or "").lower().startswith("utf")


def _print_demo_banner(console: Console, tr: Translator) -> None:
    panel_box = box.ROUNDED if _is_utf8_console(console) else box.ASCII
    body = Text()
    body.append(tr.t("wizard_demo_badge") + " ", style="bold black on yellow")
    body.append(" " + tr.t("wizard_banner_title") + "\n", style="bold cyan")
    body.append(tr.t("wizard_demo_banner_subtitle"), style="dim")
    console.print(Panel(body, box=panel_box, border_style="yellow"))


def _pause_prompt(console: Console, tr: Translator, key: str) -> None:
    try:
        input(f"\n{tr.t(key)}")
    except (EOFError, KeyboardInterrupt):
        console.print()


def _simulate_ssh_prompt(console: Console, tr: Translator) -> str:
    """Simulate v1 target-host + double-Enter SSH key prompt without touching disk or network."""
    console.print()
    console.rule(f"[bold cyan]{tr.t('wizard_section_ssh', target=tr.t('wizard_target_master'))}[/bold cyan]")
    host = Prompt.ask(tr.t("wizard_prompt_vds_host"), default="<PRIMARY_VDS>", console=console).strip()
    Prompt.ask(tr.t("wizard_prompt_vds_port"), default="22", console=console)
    Prompt.ask(tr.t("wizard_prompt_vds_user"), default="root", console=console)
    Prompt.ask(tr.t("wizard_prompt_auth_method"), default="key", console=console)
    Prompt.ask(tr.t("wizard_prompt_ssh_key_path"), default="~/.ssh/id_ed25519", console=console)
    console.print(f"[dim]{tr.t('wizard_demo_ssh_double_enter_hint')}[/dim]\n")
    return host or "<PRIMARY_VDS>"


def _simulate_phase(
    tracker: PhaseTracker,
    key: str,
    lines: list[tuple[str, float]],
    detail: str,
) -> None:
    tracker.start_phase(key)
    for line, delay_s in lines:
        tracker.push_output(line)
        time.sleep(delay_s)
    tracker.succeed_phase(key, detail)


def _run_demo_master(console: Console, tr: Translator, *, silent_mode: bool = False) -> None:
    if silent_mode:
        console.print(f"\n[bold cyan]{tr.t('wizard_demo_silent_banner')}[/bold cyan]\n")
        target_host = "<PRIMARY_VDS>"
    else:
        target_host = _simulate_ssh_prompt(console, tr)

    logger = DemoLogger()
    steps: list[tuple[str, list[tuple[str, float]], str]] = [
        (
            "ssh_connect",
            [
                (f"Connecting to root@{target_host}:22...", 0.35),
                ("Authenticated via Ed25519 key ~/.ssh/id_ed25519 (uid=0, root)", 0.35),
            ],
            tr.t("wizard_ssh_connected_root"),
        ),
        (
            "preflight",
            [
                ("Checking /etc/os-release (Ubuntu 24.04.1 LTS, x86_64)...", 0.35),
                ("RAM 1224/2048 MB free, VPN amn0=10.8.1.1, units: app-api, caddy", 0.45),
            ],
            tr.t("wizard_preflight_mode_fresh"),
        ),
        (
            "telegram_check",
            [
                ("POST https://api.telegram.org/bot***/sendMessage -> 200 OK", 0.6),
            ],
            tr.t("wizard_tg_check_ok", count=1),
        ),
        (
            "upload_files",
            [
                ("Uploading server/control_panel/main.py...", 0.35),
                ("Uploading server/telegram_bot/main.py & locales/...", 0.45),
                ("Uploading server/deploy/install_visibility_hub.sh (chmod 0755)...", 0.35),
            ],
            "48 files",
        ),
        (
            "bootstrap",
            [
                ("Installing dependencies (python3-venv, gettext-base, grafana)...", 0.6),
                ("Installing prometheus v3.2.1, alertmanager v0.28.0, node_exporter v1.9.0...", 0.7),
                ("Created virtualenv /opt/visibility-hub/venv", 0.45),
            ],
            "OK",
        ),
        (
            "install_apply",
            [
                ("Rendering prometheus.yml, alertmanager.yml, systemd units...", 0.55),
                ("systemctl enable --now vhub-* grafana-server", 0.65),
            ],
            "applied",
        ),
        (
            "verify_services",
            [
                ("Checking systemd active state for 6 Visibility Hub services...", 0.55),
                ("All 6 services active; reading /opt/visibility-hub/.env", 0.45),
            ],
            tr.t("wizard_master_detail_count"),
        ),
    ]

    with PhaseTracker(console, tr, "wizard_panel_title_master", _DEMO_MASTER_PHASES, logger) as tracker:  # type: ignore[arg-type]
        for key, lines, detail in steps:
            _simulate_phase(tracker, key, lines, detail)

    result = _DemoMasterResult(
        preflight=_DemoPreflight(),
        control_panel_url="http://10.8.1.1:8085",
        grafana_url="http://10.8.1.1:3000",
        control_panel_token="demo_tok_9f8a4c2e1b7d3a6f8810c4e2",
        grafana_admin_user="admin",
        grafana_admin_password="DemoStrongPassword!2026",
        monitored_services="app-api,caddy",
        caddy_snippet_path="/opt/visibility-hub/server/deploy/rendered/Caddyfile.snippet",
        service_statuses={svc: "active" for svc in _VHUB_SERVICES},
    )
    print_master_summary(console, tr, result)  # type: ignore[arg-type]


def _run_demo_status(console: Console, tr: Translator) -> None:
    target_host = _simulate_ssh_prompt(console, tr)
    logger = DemoLogger()
    steps: list[tuple[str, list[tuple[str, float]], str]] = [
        (
            "ssh_connect",
            [
                (f"Connecting to root@{target_host}:22...", 0.35),
                ("Authenticated via Ed25519 key ~/.ssh/id_ed25519 (uid=0, root)", 0.35),
            ],
            tr.t("wizard_ssh_connected_root"),
        ),
        (
            "status_collect",
            [
                ("Reading /proc/meminfo, ss -tlnH, ip -4 -o addr show...", 0.5),
                ("Querying 6 Visibility Hub systemd units (read-only)...", 0.55),
            ],
            "amn0=10.8.1.1",
        ),
    ]

    with PhaseTracker(console, tr, "wizard_panel_title_status", _DEMO_STATUS_PHASES, logger) as tracker:  # type: ignore[arg-type]
        for key, lines, detail in steps:
            _simulate_phase(tracker, key, lines, detail)

    panel_box = box.ROUNDED if _is_utf8_console(console) else box.ASCII
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan")
    grid.add_column()
    grid.add_row(tr.t("wizard_status_os"), "Ubuntu 24.04.1 LTS (x86_64)")
    grid.add_row(tr.t("wizard_demo_status_cpu"), Text("14%", style="bold green"))
    grid.add_row(tr.t("wizard_status_ram"), "824 / 2048 MB")
    grid.add_row(tr.t("wizard_status_swap"), "2048 / 2048 MB")
    grid.add_row(tr.t("wizard_status_vpn"), Text(tr.t("wizard_demo_status_vpn_up"), style="bold green"))
    grid.add_row(tr.t("wizard_status_ports"), "22, 80, 443, 3000, 8085, 8086, 9091, 9095, 9100")
    grid.add_row(tr.t("wizard_status_app_services"), "app-api.service, caddy")
    grid.add_row(tr.t("wizard_status_install_state"), tr.t("wizard_preflight_mode_upgrade"))

    console.print()
    console.print(
        Panel(
            grid,
            title=f"[bold cyan]{tr.t('wizard_demo_badge')} {tr.t('wizard_status_report_title')}[/bold cyan]",
            box=panel_box,
            border_style="cyan",
        )
    )

    svc_table = Table(
        title=tr.t("wizard_services_table_title"),
        box=panel_box,
        expand=True,
    )
    svc_table.add_column(tr.t("wizard_col_service"), style="bold")
    svc_table.add_column(tr.t("wizard_col_state"))
    for svc in _VHUB_SERVICES:
        svc_table.add_row(svc, Text("active", style="bold green"))
    console.print(svc_table)


def _run_demo_uninstall(console: Console, tr: Translator) -> None:
    console.print()
    console.rule(f"[bold red]{tr.t('wizard_section_uninstall')}[/bold red]")
    target_host = _simulate_ssh_prompt(console, tr)

    console.print(f"[yellow]{tr.t('wizard_uninstall_safety_note')}[/yellow]")
    raw_gf = Prompt.ask(tr.t("wizard_uninstall_prompt_grafana"), default="n", console=console).strip().lower()
    remove_grafana = raw_gf in tr.yes_tokens()

    confirm_word = Prompt.ask(
        tr.t("wizard_uninstall_confirm_prompt"),
        default="",
        console=console,
    ).strip()
    if confirm_word != "REMOVE":
        console.print(f"[yellow]{tr.t('wizard_uninstall_confirm_mismatch')}[/yellow]")
        return

    logger = DemoLogger()
    with PhaseTracker(console, tr, "wizard_panel_title_uninstall", _DEMO_UNINSTALL_PHASES, logger) as tracker:  # type: ignore[arg-type]
        _simulate_phase(
            tracker,
            "ssh_connect",
            [(f"Connecting to root@{target_host}:22 (uid=0, root)...", 0.35)],
            tr.t("wizard_ssh_connected_root"),
        )
        _simulate_phase(
            tracker,
            "stop_services",
            [("systemctl disable --now vhub-node-exporter vhub-prometheus vhub-alertmanager vhub-control-panel vhub-telegram-bot", 0.6)],
            "OK",
        )
        _simulate_phase(
            tracker,
            "remove_files",
            [
                ("Removing /etc/systemd/system/vhub-*.service and /usr/local/bin/node_exporter...", 0.45),
                ("Removing /etc/systemd/system/grafana-server.service.d/limits.conf, /opt/visibility-hub, user visibility-hub...", 0.55),
            ],
            "OK",
        )
        if remove_grafana:
            _simulate_phase(
                tracker,
                "remove_grafana",
                [("systemctl disable --now grafana-server && apt-get remove -y grafana", 0.55)],
                tr.t("wizard_uninstall_grafana_removed"),
            )
        else:
            tracker.skip_phase("remove_grafana", tr.t("wizard_uninstall_grafana_kept"))
        _simulate_phase(
            tracker,
            "reload_systemd",
            [("systemctl daemon-reload", 0.4)],
            tr.t("wizard_uninstall_done_detail"),
        )

    print_uninstall_summary(
        console,
        tr,
        _DemoUninstallResult(
            scope="master",
            host=target_host,
            install_dir="/opt/visibility-hub",
            grafana_removed=remove_grafana,
        ),  # type: ignore[arg-type]
    )


def _extract_early_lang(argv: list[str]) -> str:
    for idx, arg in enumerate(argv):
        if arg.startswith("--lang="):
            return normalize_lang(arg.split("=", 1)[1])
        if arg == "--lang" and idx + 1 < len(argv):
            return normalize_lang(argv[idx + 1])
    return "ru"


def main(argv: list[str] | None = None) -> int:
    """Entry point for Visibility Hub v1 Demo Wizard."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    tr = Translator(lang=_extract_early_lang(raw_argv))
    parser = argparse.ArgumentParser(
        prog="visibility-hub-wizard-demo",
        description=tr.t("wizard_demo_cli_description"),
    )
    parser.add_argument(
        "--silent",
        action="store_true",
        help=tr.t("wizard_demo_cli_opt_silent"),
    )
    parser.add_argument(
        "--lang",
        choices=SUPPORTED_LANGS,
        default=None,
        help=tr.t("wizard_cli_opt_lang"),
    )
    args = parser.parse_args(raw_argv)
    if args.lang:
        tr.set_lang(args.lang)

    console = make_console()
    _print_demo_banner(console, tr)

    if args.silent:
        _run_demo_master(console, tr, silent_mode=True)
        return 0

    while True:
        console.print()
        console.print(f"[bold]{tr.t('wizard_demo_badge')} {tr.t('wizard_menu_title')}[/bold]")
        console.print(f"  {tr.t('wizard_menu_opt_1')}")
        console.print(f"  {tr.t('wizard_menu_opt_2')}")
        console.print(f"  {tr.t('wizard_menu_opt_3')}")
        console.print(f"  {tr.t('wizard_menu_opt_4')}")
        console.print(f"  [dim]{tr.t('wizard_demo_lang_toggle_hint')}[/dim]")

        choice = Prompt.ask(
            tr.t("wizard_demo_menu_prompt_v1"),
            default="1",
            console=console,
        ).strip()

        if choice == "1":
            _run_demo_master(console, tr)
            _pause_prompt(console, tr, "wizard_pause_return_menu")
        elif choice == "2":
            _run_demo_status(console, tr)
            _pause_prompt(console, tr, "wizard_pause_return_menu")
        elif choice == "3":
            _run_demo_uninstall(console, tr)
            _pause_prompt(console, tr, "wizard_pause_return_menu")
        elif choice == "4":
            console.print(tr.t("wizard_bye"))
            return 0
        elif choice.lower() in {"l", "lang"}:
            new_lang = "en" if tr.lang == "ru" else "ru"
            tr.set_lang(new_lang)
            console.print(f"[green]{tr.t('wizard_demo_lang_switched', lang=new_lang.upper())}[/green]")
            _print_demo_banner(console, tr)
        else:
            console.print(f"[red]{tr.t('wizard_demo_menu_invalid_v1')}[/red]")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except Exception as exc:
        try:
            tr_err = Translator(lang=_extract_early_lang(sys.argv[1:]))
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
