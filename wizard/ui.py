# SPDX-License-Identifier: MIT
# Copyright (c) 2026 MemoryLxRd

"""Rich live phase window, streaming log writer, and localized summary views."""

from __future__ import annotations

import re
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rich import box
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.rule import Rule
from rich.spinner import Spinner
from rich.table import Table
from rich.text import Text

from wizard.i18n import Translator
from wizard.paths import get_log_file_path

if TYPE_CHECKING:
    from wizard.steps.master import MasterDeployResult
    from wizard.steps.preflight import PreflightResult
    from wizard.steps.uninstall import UninstallResult
    from wizard.steps.worker import WorkerDeployResult

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")


def sanitize_line(text: str) -> str:
    """Strip ANSI escape sequences and normalize carriage returns from terminal output."""
    cleaned = _ANSI_ESCAPE_RE.sub("", text)
    if "\r" in cleaned:
        parts = [p for p in cleaned.split("\r") if p.strip()]
        cleaned = parts[-1] if parts else ""
    return cleaned.rstrip("\n")


def redact_secrets(text: str, secrets: Sequence[str]) -> str:
    """Replace any configured secret substrings with *** before logging or printing."""
    masked = text
    for secret in secrets:
        if secret and secret in masked:
            masked = masked.replace(secret, "***")
    return masked


def make_console() -> Console:
    """Create a Rich Console safely configured for UTF-8 and Windows codepages."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    return Console(highlight=False)


def _is_utf8_console(console: Console) -> bool:
    encoding = (console.encoding or "").lower()
    return encoding.startswith("utf")


class RunLogger:
    """Thread-safe streaming file logger writing all remote output to wizard_run.log."""

    def __init__(self, log_path: Path | None = None, secrets: Sequence[str] = ()) -> None:
        self.log_path = log_path or get_log_file_path()
        self.secrets = sorted({s for s in secrets if s}, key=len, reverse=True)
        self._lock = threading.Lock()
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.log_path.open("a", encoding="utf-8")

    def add_secrets(self, secrets: Sequence[str]) -> None:
        """Register additional secrets to mask in subsequent log entries."""
        with self._lock:
            merged = set(self.secrets) | {s for s in secrets if s and len(s) >= 3}
            self.secrets = sorted(merged, key=len, reverse=True)

    def mask(self, text: str) -> str:
        """Mask registered secrets inside text."""
        with self._lock:
            return redact_secrets(text, self.secrets)

    def log(self, message: str) -> None:
        """Write a timestamped, secret-redacted line to wizard_run.log."""
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        safe = self.mask(sanitize_line(message))
        with self._lock:
            if not self._fh.closed:
                self._fh.write(f"[{ts}] {safe}\n")
                self._fh.flush()

    def close(self) -> None:
        """Flush and close the underlying log file."""
        with self._lock:
            if not self._fh.closed:
                self._fh.flush()
                self._fh.close()


class PhaseStatus(str, Enum):
    """Lifecycle states of a deployment/diagnostics phase."""

    PENDING = "PENDING"
    RUNNING = "RUNNING"
    OK = "OK"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


@dataclass(slots=True)
class PhaseRecord:
    """Tracked runtime state of a single phase row."""

    key: str
    title: str
    status: PhaseStatus = PhaseStatus.PENDING
    started_at: float | None = None
    finished_at: float | None = None
    detail: str = ""


def _format_elapsed(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:4.1f}s"
    mins, secs = divmod(int(seconds), 60)
    return f"{mins:02d}:{secs:02d}"


class PhaseTracker:
    """Live Rich status window displaying phases, spinner, timer, and last 1-2 output lines."""

    def __init__(
        self,
        console: Console,
        tr: Translator,
        title_key: str,
        phases: Sequence[tuple[str, str]],
        logger: RunLogger,
    ) -> None:
        self.console = console
        self.tr = tr
        self.title = tr.t(title_key)
        self.logger = logger
        self._lock = threading.Lock()
        self._utf8 = _is_utf8_console(console)
        self._spinner = Spinner("dots" if self._utf8 else "line", style="cyan")
        self._tail: deque[str] = deque(maxlen=2)
        self._records: dict[str, PhaseRecord] = {
            key: PhaseRecord(key=key, title=tr.t(label_key))
            for key, label_key in phases
        }
        self._order: list[str] = [key for key, _ in phases]
        self._live: Live | None = None

    def __enter__(self) -> PhaseTracker:
        self.logger.log(f"=== {self.title} ===")
        self._live = Live(
            get_renderable=self._render,
            console=self.console,
            refresh_per_second=8,
            transient=False,
        )
        self._live.__enter__()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._live is not None:
            try:
                self._live.refresh()
            finally:
                try:
                    self._live.__exit__(exc_type, exc, tb)
                finally:
                    self._live = None

    def _refresh(self) -> None:
        if self._live is not None:
            self._live.refresh()

    @contextmanager
    def paused(self) -> Iterator[None]:
        """Temporarily stop Live rendering so interactive prompts can safely use console I/O."""
        if self._live is None:
            yield
            return
        self._live.stop()
        try:
            yield
        finally:
            self._live.start(refresh=True)

    def start_phase(self, key: str, detail: str = "") -> None:
        """Transition a phase to RUNNING and start its timer."""
        with self._lock:
            rec = self._records[key]
            rec.status = PhaseStatus.RUNNING
            rec.started_at = time.monotonic()
            rec.finished_at = None
            if detail:
                rec.detail = self.logger.mask(detail)
        self.logger.log(f"[PHASE START] {rec.title}" + (f" ({detail})" if detail else ""))
        self._refresh()

    def succeed_phase(self, key: str, detail: str = "") -> None:
        """Transition a phase to OK and freeze its elapsed timer."""
        with self._lock:
            rec = self._records[key]
            if rec.started_at is None:
                rec.started_at = time.monotonic()
            rec.finished_at = time.monotonic()
            rec.status = PhaseStatus.OK
            if detail:
                rec.detail = self.logger.mask(detail)
        self.logger.log(f"[PHASE OK] {rec.title}" + (f" — {detail}" if detail else ""))
        self._refresh()

    def fail_phase(self, key: str, detail: str = "") -> None:
        """Transition a phase to FAILED and freeze its elapsed timer."""
        with self._lock:
            rec = self._records[key]
            if rec.started_at is None:
                rec.started_at = time.monotonic()
            rec.finished_at = time.monotonic()
            rec.status = PhaseStatus.FAILED
            if detail:
                rec.detail = self.logger.mask(detail)
        self.logger.log(f"[PHASE FAILED] {rec.title}" + (f" — {detail}" if detail else ""))
        self._refresh()

    def skip_phase(self, key: str, detail: str = "") -> None:
        """Transition a phase to SKIPPED."""
        with self._lock:
            rec = self._records[key]
            rec.status = PhaseStatus.SKIPPED
            rec.started_at = None
            rec.finished_at = None
            if detail:
                rec.detail = self.logger.mask(detail)
        self.logger.log(f"[PHASE SKIPPED] {rec.title}" + (f" — {detail}" if detail else ""))
        self._refresh()

    def push_output(self, line: str) -> None:
        """Record a remote stdout/stderr line into wizard_run.log and the 2-line footer."""
        cleaned = sanitize_line(line)
        if not cleaned.strip():
            return
        safe = self.logger.mask(cleaned)
        self.logger.log(f"  | {safe}")
        with self._lock:
            display_line = safe.strip()
            if len(display_line) > 110:
                display_line = display_line[:107] + "..."
            self._tail.append(display_line)
        self._refresh()

    def log_event(self, message: str) -> None:
        """Log a high-level diagnostic line and show it in the tail area."""
        self.push_output(message)

    def run_phase(
        self,
        key: str,
        fn: Callable[[], Any],
        detail_fn: Callable[[Any], str] | None = None,
    ) -> Any:
        """Execute fn wrapped in start_phase / succeed_phase / fail_phase."""
        self.start_phase(key)
        try:
            result = fn()
        except Exception as exc:
            self.fail_phase(key, str(exc))
            raise
        detail = detail_fn(result) if detail_fn is not None else ""
        self.succeed_phase(key, detail)
        return result

    def _render(self) -> Panel:
        table_box = box.SIMPLE_HEAVY if self._utf8 else box.ASCII
        panel_box = box.ROUNDED if self._utf8 else box.ASCII

        table = Table(
            box=table_box,
            expand=True,
            show_header=True,
            header_style="bold cyan",
            pad_edge=False,
        )
        table.add_column(self.tr.t("wizard_col_phase"), ratio=3, no_wrap=False)
        table.add_column(self.tr.t("wizard_col_status"), width=14, no_wrap=True)
        table.add_column(self.tr.t("wizard_col_time"), width=8, justify="right", no_wrap=True)
        table.add_column(self.tr.t("wizard_col_detail"), ratio=3, no_wrap=False)

        with self._lock:
            now = time.monotonic()
            for key in self._order:
                rec = self._records[key]
                elapsed = "--"
                if rec.started_at is not None:
                    end = rec.finished_at if rec.finished_at is not None else now
                    elapsed = _format_elapsed(max(0.0, end - rec.started_at))

                if rec.status == PhaseStatus.RUNNING:
                    status_cell: Any = Table.grid(padding=(0, 1))
                    status_cell.add_row(
                        self._spinner,
                        Text(self.tr.t("wizard_status_running"), style="bold cyan"),
                    )
                elif rec.status == PhaseStatus.OK:
                    status_cell = Text(self.tr.t("wizard_status_ok"), style="bold green")
                elif rec.status == PhaseStatus.FAILED:
                    status_cell = Text(self.tr.t("wizard_status_failed"), style="bold red")
                elif rec.status == PhaseStatus.SKIPPED:
                    status_cell = Text(self.tr.t("wizard_status_skipped"), style="yellow")
                else:
                    status_cell = Text(self.tr.t("wizard_status_pending"), style="dim")

                detail_text = Text(rec.detail, style="dim" if rec.status == PhaseStatus.PENDING else "")
                table.add_row(rec.title, status_cell, elapsed, detail_text)

            tail_lines = list(self._tail)

        if tail_lines:
            tail_block = Text("\n".join(tail_lines), style="dim")
        else:
            tail_block = Text(self.tr.t("wizard_output_waiting"), style="dim italic")

        content = Group(
            table,
            Rule(title=self.tr.t("wizard_output_title"), style="dim", characters="-"),
            tail_block,
        )
        return Panel(content, title=f"[bold]{self.title}[/bold]", box=panel_box, border_style="cyan")


def print_banner(console: Console, tr: Translator) -> None:
    """Print localized wizard header banner."""
    panel_box = box.ROUNDED if _is_utf8_console(console) else box.ASCII
    body = Text()
    body.append(tr.t("wizard_banner_title") + "\n", style="bold cyan")
    body.append(tr.t("wizard_banner_subtitle"), style="dim")
    console.print(Panel(body, box=panel_box, border_style="cyan"))


def print_errors(console: Console, tr: Translator, title_key: str, errors: Sequence[str]) -> None:
    """Print validation or execution errors in a highlighted panel."""
    panel_box = box.ROUNDED if _is_utf8_console(console) else box.ASCII
    lines = "\n".join(f"• {err}" for err in errors)
    console.print(
        Panel(
            Text(lines, style="red"),
            title=f"[bold red]{tr.t(title_key)}[/bold red]",
            box=panel_box,
            border_style="red",
        )
    )


def _render_services_table(console: Console, tr: Translator, statuses: dict[str, str]) -> Table:
    table_box = box.ROUNDED if _is_utf8_console(console) else box.ASCII
    table = Table(
        title=tr.t("wizard_services_table_title"),
        box=table_box,
        expand=True,
    )
    table.add_column(tr.t("wizard_col_service"), style="bold")
    table.add_column(tr.t("wizard_col_state"))
    for svc, state in statuses.items():
        style = "green" if state == "active" else "red"
        table.add_row(svc, Text(state, style=style))
    return table


def print_master_summary(
    console: Console,
    tr: Translator,
    result: MasterDeployResult,
) -> None:
    """Print final deployment summary for Master Node."""
    panel_box = box.ROUNDED if _is_utf8_console(console) else box.ASCII
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan")
    grid.add_column()

    mode_str = (
        tr.t("wizard_preflight_mode_upgrade")
        if result.preflight.is_upgrade
        else tr.t("wizard_preflight_mode_fresh")
    )
    grid.add_row(tr.t("wizard_summary_mode"), mode_str)
    grid.add_row(tr.t("wizard_summary_control_panel_url"), result.control_panel_url)
    grid.add_row(tr.t("wizard_summary_grafana_url"), result.grafana_url)
    grid.add_row(tr.t("wizard_summary_cp_token"), result.control_panel_token)
    grid.add_row(tr.t("wizard_summary_grafana_user"), result.grafana_admin_user)
    grid.add_row(tr.t("wizard_summary_grafana_password"), result.grafana_admin_password)
    grid.add_row(
        tr.t("wizard_summary_vpn_bind"),
        f"{result.preflight.vpn_interface} ({result.preflight.vpn_ip})",
    )
    grid.add_row(
        tr.t("wizard_summary_monitored_services"),
        result.monitored_services or tr.t("wizard_status_none"),
    )

    console.print()
    console.print(
        Panel(
            grid,
            title=f"[bold green]{tr.t('wizard_master_summary_title')}[/bold green]",
            box=panel_box,
            border_style="green",
        )
    )
    console.print(_render_services_table(console, tr, result.service_statuses))
    tg_warn = getattr(result, "telegram_notify_warning", "")
    if tg_warn:
        console.print(f"[yellow]{tg_warn}[/yellow]")
    if result.preflight.low_ram_warning:
        console.print(
            f"[yellow]{tr.t('wizard_preflight_low_ram_warn', free_mb=result.preflight.ram_available_mb, swap_mb=result.preflight.swap_free_mb)}[/yellow]"
        )
    if result.preflight.vpn_fallback_used:
        console.print(f"[yellow]{tr.t('wizard_preflight_vpn_fallback_warn')}[/yellow]")
    console.print(
        f"[dim]{tr.t('wizard_summary_caddy_hint', snippet_path=result.caddy_snippet_path)}[/dim]"
    )


def print_worker_summary(
    console: Console,
    tr: Translator,
    result: WorkerDeployResult,
) -> None:
    """Print final summary for Worker Node attachment."""
    panel_box = box.ROUNDED if _is_utf8_console(console) else box.ASCII
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan")
    grid.add_column()

    grid.add_row(tr.t("wizard_worker_summary_node"), result.node_name)
    grid.add_row(tr.t("wizard_worker_summary_endpoint"), result.endpoint)
    grid.add_row(tr.t("wizard_worker_summary_service"), result.service_state)
    grid.add_row(tr.t("wizard_worker_summary_target_path"), result.target_path)
    grid.add_row(tr.t("wizard_worker_summary_prom_reload"), result.prometheus_reload_status)

    console.print()
    console.print(
        Panel(
            grid,
            title=f"[bold green]{tr.t('wizard_worker_summary_title')}[/bold green]",
            box=panel_box,
            border_style="green",
        )
    )
    if not result.uploaded_to_master:
        console.print(
            f"[yellow]{tr.t('wizard_worker_summary_manual_copy_hint', path=result.expected_master_target_path)}[/yellow]"
        )
        console.print(Panel(result.target_json, box=panel_box, border_style="dim"))


def print_status_report(
    console: Console,
    tr: Translator,
    report: PreflightResult,
) -> None:
    """Print read-only Dry-Run / Status diagnostics report."""
    panel_box = box.ROUNDED if _is_utf8_console(console) else box.ASCII
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan")
    grid.add_column()

    install_state = (
        tr.t("wizard_preflight_mode_upgrade")
        if report.is_upgrade
        else tr.t("wizard_not_configured")
    )
    ports_str = ", ".join(str(p) for p in report.listening_ports) or tr.t("wizard_status_none")
    apps_str = ", ".join(report.discovered_services) or tr.t("wizard_status_none")
    vpn_str = f"{report.vpn_interface} ({report.vpn_ip})"

    grid.add_row(tr.t("wizard_status_os"), f"{report.os_name} ({report.arch})")
    grid.add_row(
        tr.t("wizard_status_ram"),
        f"{report.ram_available_mb} / {report.ram_total_mb} MB",
    )
    grid.add_row(
        tr.t("wizard_status_swap"),
        f"{report.swap_free_mb} / {report.swap_total_mb} MB",
    )
    grid.add_row(tr.t("wizard_status_vpn"), vpn_str)
    grid.add_row(tr.t("wizard_status_ports"), ports_str)
    grid.add_row(tr.t("wizard_status_app_services"), apps_str)
    grid.add_row(tr.t("wizard_status_install_state"), install_state)

    console.print()
    console.print(
        Panel(
            grid,
            title=f"[bold cyan]{tr.t('wizard_status_report_title')}[/bold cyan]",
            box=panel_box,
            border_style="cyan",
        )
    )
    console.print(_render_services_table(console, tr, report.vhub_service_statuses))
    if report.low_ram_warning:
        console.print(
            f"[yellow]{tr.t('wizard_preflight_low_ram_warn', free_mb=report.ram_available_mb, swap_mb=report.swap_free_mb)}[/yellow]"
        )
    if report.vpn_fallback_used:
        console.print(f"[yellow]{tr.t('wizard_preflight_vpn_fallback_warn')}[/yellow]")


def print_uninstall_summary(
    console: Console,
    tr: Translator,
    result: UninstallResult,
) -> None:
    """Print final summary after safe Visibility Hub uninstall."""
    panel_box = box.ROUNDED if _is_utf8_console(console) else box.ASCII
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan")
    grid.add_column()

    scope_label = (
        tr.t("wizard_uninstall_scope_1")
        if result.scope == "worker"
        else tr.t("wizard_uninstall_scope_2")
    )
    grafana_label = (
        tr.t("wizard_uninstall_grafana_removed")
        if result.grafana_removed
        else tr.t("wizard_uninstall_grafana_kept")
    )
    grid.add_row(tr.t("wizard_uninstall_summary_scope"), scope_label)
    grid.add_row(tr.t("wizard_uninstall_summary_host"), result.host)
    if result.scope == "master":
        grid.add_row(tr.t("wizard_uninstall_summary_grafana"), grafana_label)

    console.print()
    console.print(
        Panel(
            grid,
            title=f"[bold green]{tr.t('wizard_uninstall_summary_title')}[/bold green]",
            box=panel_box,
            border_style="green",
        )
    )
    console.print(f"[dim]{tr.t('wizard_uninstall_safety_note')}[/dim]")
