# SPDX-License-Identifier: MIT
# Copyright (c) 2026 MemoryLxRd

"""Modular deployment and diagnostics pipeline steps."""

from wizard.steps.master import MasterDeployResult, run_master_pipeline
from wizard.steps.preflight import PreflightResult, run_preflight
from wizard.steps.status import run_status_pipeline
from wizard.steps.telegram_check import TelegramCheckResult, check_telegram
from wizard.steps.uninstall import UninstallResult, run_uninstall_pipeline
from wizard.steps.worker import WorkerDeployResult, run_worker_pipeline

__all__ = [
    "MasterDeployResult",
    "PreflightResult",
    "TelegramCheckResult",
    "UninstallResult",
    "WorkerDeployResult",
    "check_telegram",
    "run_master_pipeline",
    "run_preflight",
    "run_status_pipeline",
    "run_uninstall_pipeline",
    "run_worker_pipeline",
]
