# SPDX-License-Identifier: MIT
# Copyright (c) 2026 MemoryLxRd

"""Shared remote helpers for node_exporter installation and service health verification."""

from __future__ import annotations

import shlex
import time
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from wizard.i18n import Translator
from wizard.ssh_client import SSHClientWrapper

if TYPE_CHECKING:
    from wizard.ui import PhaseTracker

DEFAULT_NODE_EXPORTER_VERSION = "1.9.0"


def connect_ssh_in_phase(
    ssh: SSHClientWrapper,
    phase_key: str,
    tr: Translator,
    tracker: PhaseTracker,
) -> None:
    """Connect SSH inside a tracked phase so connection errors mark the phase FAILED."""
    tracker.start_phase(phase_key)
    try:
        ssh.connect()
    except Exception as exc:
        tracker.fail_phase(phase_key, str(exc))
        raise
    ssh_detail = (
        tr.t("wizard_ssh_connected_root")
        if ssh.is_root
        else tr.t("wizard_ssh_connected_sudo", uid=ssh.uid)
    )
    tracker.log_event(ssh_detail)
    tracker.succeed_phase(phase_key, ssh_detail)


def map_go_arch(uname_m: str) -> str | None:
    """Map Linux `uname -m` to Prometheus/node_exporter release architecture."""
    norm = uname_m.strip().lower()
    if norm in {"x86_64", "amd64"}:
        return "amd64"
    if norm in {"aarch64", "arm64"}:
        return "arm64"
    return None


def ensure_node_exporter_binary(
    ssh: SSHClientWrapper,
    arch: str,
    version: str,
    tr: Translator,
    on_line: Callable[[str], None] | None = None,
) -> None:
    """Ensure /usr/local/bin/node_exporter exists; install official tarball if absent."""
    exists = ssh.run_stream("test -x /usr/local/bin/node_exporter", sudo=False, check=False)
    if exists.exit_code == 0:
        if on_line is not None:
            on_line(tr.t("wizard_node_exporter_exists"))
        return

    go_arch = map_go_arch(arch)
    if go_arch is None:
        raise RuntimeError(tr.t("wizard_worker_unsupported_arch", arch=arch))

    clean_version = (version or DEFAULT_NODE_EXPORTER_VERSION).lstrip("v").strip()
    if on_line is not None:
        on_line(
            tr.t("wizard_node_exporter_installing", version=clean_version, arch=go_arch)
        )

    folder = f"node_exporter-{clean_version}.linux-{go_arch}"
    url = (
        f"https://github.com/prometheus/node_exporter/releases/download/"
        f"v{clean_version}/{folder}.tar.gz"
    )
    script = "\n".join(
        [
            "set -euo pipefail",
            'tmp_dir="$(mktemp -d)"',
            'trap \'rm -rf "${tmp_dir}"\' EXIT',
            f'curl -fsSL {shlex.quote(url)} -o "${{tmp_dir}}/ne.tar.gz"',
            'tar -xzf "${tmp_dir}/ne.tar.gz" -C "${tmp_dir}"',
            f'install -m 0755 "${{tmp_dir}}/{folder}/node_exporter" /usr/local/bin/node_exporter',
        ]
    )
    ssh.run_stream(
        script,
        sudo=True,
        check=True,
        on_line=on_line,
        log_label=f"install node_exporter v{clean_version} ({go_arch})",
    )


def wait_for_services_active(
    ssh: SSHClientWrapper,
    services: Sequence[str],
    retries: int = 5,
    delay_s: float = 2.0,
) -> dict[str, str]:
    """Poll `systemctl is-active` for services until active or retries exhausted."""
    statuses: dict[str, str] = {svc: "unknown" for svc in services}
    if not services:
        return statuses

    quoted = " ".join(shlex.quote(svc) for svc in services)
    cmd = f'for s in {quoted}; do st=$(systemctl is-active "$s" 2>/dev/null || true); echo "$s=${{st:-inactive}}"; done'

    for attempt in range(retries):
        res = ssh.run_stream(cmd, sudo=False, check=False)
        for line in res.stdout.splitlines():
            if "=" in line:
                name, state = line.split("=", 1)
                if name.strip() in statuses:
                    statuses[name.strip()] = state.strip() or "inactive"
        if all(state == "active" for state in statuses.values()):
            break
        if attempt < retries - 1:
            time.sleep(delay_s)

    return statuses
