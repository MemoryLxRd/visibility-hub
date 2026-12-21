# SPDX-License-Identifier: MIT
# Copyright (c) 2026 MemoryLxRd

"""Resource and runtime path resolution for source and PyInstaller runs."""

from __future__ import annotations

import sys
from pathlib import Path


def is_frozen() -> bool:
    """Return True when running from a PyInstaller-bundled executable."""
    return bool(getattr(sys, "frozen", False))


def get_resource_root() -> Path:
    """Return root directory containing bundled assets (locales/, server/, templates)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if is_frozen() and meipass:
        return Path(str(meipass)).resolve()
    return Path(__file__).resolve().parent.parent


def get_runtime_root() -> Path:
    """Return writable directory for runtime outputs (logs, saved wizard.env)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path.cwd()


def get_locales_dir() -> Path:
    """Return path to the localization JSON directory."""
    return get_resource_root() / "locales"


def get_server_dir() -> Path:
    """Return path to the bundled server/ directory for SFTP upload."""
    return get_resource_root() / "server"


def get_env_example_path() -> Path:
    """Return path to the root .env.example template."""
    return get_resource_root() / ".env.example"


def get_wizard_env_example_path() -> Path:
    """Return path to wizard/wizard.env.example template."""
    return get_resource_root() / "wizard" / "wizard.env.example"


def get_default_config_path() -> Path:
    """Return default wizard.env path based on source vs frozen execution."""
    if is_frozen():
        runtime_root = get_runtime_root()
        direct = runtime_root / "wizard.env"
        nested = runtime_root / "wizard" / "wizard.env"
        if direct.is_file():
            return direct
        if nested.is_file():
            return nested
        return direct
    return get_resource_root() / "wizard" / "wizard.env"


def resolve_config_path(raw_path: str | None) -> Path:
    """Resolve user-supplied --config path or fall back to default wizard.env."""
    if not raw_path:
        return get_default_config_path()
    candidate = Path(raw_path).expanduser()
    if candidate.is_absolute() or candidate.exists():
        return candidate
    if is_frozen():
        runtime_candidate = get_runtime_root() / candidate
        if runtime_candidate.exists():
            return runtime_candidate
    return candidate


def get_log_file_path() -> Path:
    """Return path to wizard_run.log in the runtime directory."""
    return get_runtime_root() / "wizard_run.log"
