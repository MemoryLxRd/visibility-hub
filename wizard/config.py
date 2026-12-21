# SPDX-License-Identifier: MIT
# Copyright (c) 2026 MemoryLxRd

"""Wizard configuration model, .env I/O, and strict pre-flight validation."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from dotenv import dotenv_values

from wizard.i18n import SUPPORTED_LANGS, Translator

_TG_TOKEN_RE = re.compile(r"^\d+:[A-Za-z0-9_-]{20,}$")
_IFACE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,15}$")
_UNIT_RE = re.compile(r"^[A-Za-z0-9@._:-]{1,128}$")
_NODE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
_POSIX_PATH_RE = re.compile(r"^/[A-Za-z0-9._/-]+$")

_PLACEHOLDER_TOKENS = {"your_bot_token_here", "<TELEGRAM_BOT_TOKEN>"}
_PLACEHOLDER_PASSWORDS = {"change_me_strong_password", "<CHANGE_ME>", "changeme", "admin"}
_PLACEHOLDER_HOSTS = {"<PRIMARY_VDS>", "<WORKER_VDS>", "<VDS_HOST>", "example.com"}


@dataclass(slots=True)
class SSHConfig:
    """SSH/SFTP connection parameters for a target VDS."""

    host: str = ""
    port: int = 22
    user: str = "root"
    key_path: str = ""
    key_passphrase: str = ""
    password: str = ""
    sudo_password: str = ""


@dataclass(slots=True)
class WizardConfig:
    """Complete deployment configuration mapped to wizard.env fields."""

    # Master VDS SSH
    vds_host: str = ""
    vds_port: int = 22
    vds_user: str = "root"
    ssh_key_path: str = ""
    ssh_key_passphrase: str = ""
    vds_password: str = ""
    sudo_password: str = ""

    # Master Deployment
    vpn_interface: str = ""
    monitored_services: str = ""
    app_service_name: str = "app.service"
    telegram_bot_token: str = ""
    telegram_allowed_chat_ids: str = ""
    bot_lang: str = "ru"
    grafana_admin_password: str = ""
    install_dir: str = "/opt/visibility-hub"

    # Worker VDS (for --mode worker)
    worker_host: str = ""
    worker_port: int = 22
    worker_user: str = "root"
    worker_ssh_key_path: str = ""
    worker_ssh_key_passphrase: str = ""
    worker_password: str = ""
    worker_sudo_password: str = ""
    worker_vpn_interface: str = ""
    worker_node_name: str = "worker-1"
    worker_node_exporter_port: int = 9100
    worker_monitored_services: str = ""
    worker_node_exporter_version: str = "1.9.0"

    # Raw port strings preserved when loaded from config for validation reporting
    _raw_vds_port: str = "22"
    _raw_worker_port: str = "22"
    _raw_worker_exporter_port: str = "9100"

    @property
    def master_ssh(self) -> SSHConfig:
        """Build SSHConfig for Master VDS."""
        return SSHConfig(
            host=self.vds_host.strip(),
            port=self.vds_port,
            user=self.vds_user.strip(),
            key_path=self.ssh_key_path.strip(),
            key_passphrase=self.ssh_key_passphrase,
            password=self.vds_password,
            sudo_password=self.sudo_password,
        )

    @property
    def worker_ssh(self) -> SSHConfig:
        """Build SSHConfig for Worker VDS."""
        return SSHConfig(
            host=self.worker_host.strip(),
            port=self.worker_port,
            user=self.worker_user.strip(),
            key_path=self.worker_ssh_key_path.strip(),
            key_passphrase=self.worker_ssh_key_passphrase,
            password=self.worker_password,
            sudo_password=self.worker_sudo_password,
        )


def _parse_int(raw: str | None, default: int) -> tuple[int, str]:
    text = (raw or "").strip()
    if not text:
        return default, str(default)
    try:
        return int(text), text
    except ValueError:
        return -1, text


def config_from_mapping(values: Mapping[str, str | None]) -> WizardConfig:
    """Create a WizardConfig from an environment/dotenv mapping."""
    def get(key: str, default: str = "") -> str:
        val = values.get(key)
        return default if val is None else str(val).strip()

    def get_secret(key: str) -> str:
        val = values.get(key)
        return "" if val is None else str(val)

    vds_port, raw_vds_port = _parse_int(values.get("VDS_PORT"), 22)
    worker_port, raw_worker_port = _parse_int(values.get("WORKER_PORT"), 22)
    worker_exp_port, raw_worker_exp_port = _parse_int(
        values.get("WORKER_NODE_EXPORTER_PORT"), 9100
    )

    return WizardConfig(
        vds_host=get("VDS_HOST"),
        vds_port=vds_port,
        vds_user=get("VDS_USER", "root") or "root",
        ssh_key_path=get("SSH_KEY_PATH"),
        ssh_key_passphrase=get_secret("SSH_KEY_PASSPHRASE"),
        vds_password=get_secret("VDS_PASSWORD"),
        sudo_password=get_secret("SUDO_PASSWORD"),
        vpn_interface=get("VPN_INTERFACE"),
        monitored_services=get("MONITORED_SERVICES"),
        app_service_name=get("APP_SERVICE_NAME", "app.service"),
        telegram_bot_token=get("TELEGRAM_BOT_TOKEN"),
        telegram_allowed_chat_ids=get("TELEGRAM_ALLOWED_CHAT_IDS"),
        bot_lang=get("BOT_LANG", "ru") or "ru",
        grafana_admin_password=get_secret("GRAFANA_ADMIN_PASSWORD"),
        install_dir=get("INSTALL_DIR", "/opt/visibility-hub") or "/opt/visibility-hub",
        worker_host=get("WORKER_HOST"),
        worker_port=worker_port,
        worker_user=get("WORKER_USER", "root") or "root",
        worker_ssh_key_path=get("WORKER_SSH_KEY_PATH"),
        worker_ssh_key_passphrase=get_secret("WORKER_SSH_KEY_PASSPHRASE"),
        worker_password=get_secret("WORKER_PASSWORD"),
        worker_sudo_password=get_secret("WORKER_SUDO_PASSWORD"),
        worker_vpn_interface=get("WORKER_VPN_INTERFACE"),
        worker_node_name=get("WORKER_NODE_NAME", "worker-1") or "worker-1",
        worker_node_exporter_port=worker_exp_port,
        worker_monitored_services=get("WORKER_MONITORED_SERVICES"),
        worker_node_exporter_version=get("WORKER_NODE_EXPORTER_VERSION", "1.9.0") or "1.9.0",
        _raw_vds_port=raw_vds_port,
        _raw_worker_port=raw_worker_port,
        _raw_worker_exporter_port=raw_worker_exp_port,
    )


def load_config_from_env(path: Path) -> WizardConfig:
    """Load WizardConfig from a dotenv file."""
    raw = dotenv_values(dotenv_path=path, encoding="utf-8-sig")
    return config_from_mapping(raw)


def _format_env_value(value: str) -> str:
    """Quote a dotenv value safely when it contains spaces, #, $, or quotes."""
    if not value:
        return ""
    needs_quotes = any(ch in value for ch in (" ", "\t", "#", "$", '"', "'", "\n", "\r"))
    if not needs_quotes:
        return value
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("\n", "\\n")
        .replace("\r", "")
    )
    return f'"{escaped}"'


def save_config_to_env(config: WizardConfig, path: Path) -> None:
    """Persist WizardConfig to a .env file for future silent runs."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pairs = [
        ("VDS_HOST", config.vds_host.strip()),
        ("VDS_PORT", str(config.vds_port)),
        ("VDS_USER", config.vds_user.strip()),
        ("SSH_KEY_PATH", config.ssh_key_path.strip()),
        ("SSH_KEY_PASSPHRASE", config.ssh_key_passphrase),
        ("VDS_PASSWORD", config.vds_password),
        ("SUDO_PASSWORD", config.sudo_password),
        ("VPN_INTERFACE", config.vpn_interface.strip()),
        ("MONITORED_SERVICES", config.monitored_services.strip()),
        ("APP_SERVICE_NAME", config.app_service_name.strip()),
        ("TELEGRAM_BOT_TOKEN", config.telegram_bot_token.strip()),
        ("TELEGRAM_ALLOWED_CHAT_IDS", config.telegram_allowed_chat_ids.strip()),
        ("BOT_LANG", config.bot_lang.strip().lower() or "ru"),
        ("GRAFANA_ADMIN_PASSWORD", config.grafana_admin_password),
        ("INSTALL_DIR", config.install_dir.strip() or "/opt/visibility-hub"),
        ("WORKER_HOST", config.worker_host.strip()),
        ("WORKER_PORT", str(config.worker_port)),
        ("WORKER_USER", config.worker_user.strip()),
        ("WORKER_SSH_KEY_PATH", config.worker_ssh_key_path.strip()),
        ("WORKER_SSH_KEY_PASSPHRASE", config.worker_ssh_key_passphrase),
        ("WORKER_PASSWORD", config.worker_password),
        ("WORKER_SUDO_PASSWORD", config.worker_sudo_password),
        ("WORKER_VPN_INTERFACE", config.worker_vpn_interface.strip()),
        ("WORKER_NODE_NAME", config.worker_node_name.strip()),
        ("WORKER_NODE_EXPORTER_PORT", str(config.worker_node_exporter_port)),
        ("WORKER_MONITORED_SERVICES", config.worker_monitored_services.strip()),
        ("WORKER_NODE_EXPORTER_VERSION", config.worker_node_exporter_version.strip() or "1.9.0"),
    ]
    lines = [
        "# Generated by Visibility Hub Wizard",
        *[f"{k}={_format_env_value(v)}" for k, v in pairs],
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")
    if os.name != "nt":
        os.chmod(path, 0o600)


def collect_secrets(config: WizardConfig) -> list[str]:
    """Return non-empty secret strings to redact from logs and UI output."""
    candidates = [
        config.ssh_key_passphrase,
        config.vds_password,
        config.sudo_password,
        config.telegram_bot_token,
        config.grafana_admin_password,
        config.worker_ssh_key_passphrase,
        config.worker_password,
        config.worker_sudo_password,
    ]
    return sorted({s for s in candidates if s and len(s) >= 3}, key=len, reverse=True)


def _validate_ssh_block(
    errors: list[str],
    tr: Translator,
    *,
    target_label: str,
    host: str,
    host_field: str,
    port: int,
    raw_port: str,
    port_field: str,
    user: str,
    user_field: str,
    key_path: str,
    key_field: str,
    password: str,
) -> None:
    cleaned_host = host.strip()
    if not cleaned_host or cleaned_host in _PLACEHOLDER_HOSTS:
        errors.append(tr.t("wizard_err_host_required", field=host_field))
    elif cleaned_host == "0.0.0.0":
        errors.append(tr.t("wizard_err_bind_all_forbidden", field=host_field))

    if not (1 <= port <= 65535):
        errors.append(tr.t("wizard_err_port_range", field=port_field, value=raw_port or port))

    if not user.strip():
        errors.append(tr.t("wizard_err_user_required", field=user_field))

    cleaned_key = key_path.strip()
    has_key = False
    if cleaned_key:
        expanded = Path(cleaned_key).expanduser()
        if not expanded.is_file():
            errors.append(tr.t("wizard_err_ssh_key_not_found", field=key_field, path=cleaned_key))
        else:
            has_key = True

    if not has_key and not password:
        errors.append(tr.t("wizard_err_auth_missing", target=target_label))


def _validate_install_dir(errors: list[str], tr: Translator, install_dir: str) -> None:
    cleaned = install_dir.strip()
    if (
        not cleaned
        or not _POSIX_PATH_RE.match(cleaned)
        or "//" in cleaned
        or "/../" in cleaned
        or cleaned.endswith("/..")
    ):
        errors.append(tr.t("wizard_err_install_dir", value=install_dir))


def _validate_unit_csv(errors: list[str], tr: Translator, csv_val: str, field: str) -> None:
    if not csv_val.strip():
        return
    for item in csv_val.split(","):
        cleaned = item.strip()
        if not cleaned or not _UNIT_RE.match(cleaned):
            errors.append(tr.t("wizard_err_service_name_invalid", field=field, value=cleaned))
            return


def validate_config(config: WizardConfig, mode: str, tr: Translator) -> list[str]:
    """Strictly validate configuration before making any server modifications."""
    errors: list[str] = []

    if mode in {"master", "status", "uninstall"}:
        _validate_ssh_block(
            errors,
            tr,
            target_label=tr.t("wizard_target_master"),
            host=config.vds_host,
            host_field="VDS_HOST",
            port=config.vds_port,
            raw_port=config._raw_vds_port,
            port_field="VDS_PORT",
            user=config.vds_user,
            user_field="VDS_USER",
            key_path=config.ssh_key_path,
            key_field="SSH_KEY_PATH",
            password=config.vds_password,
        )
        _validate_install_dir(errors, tr, config.install_dir)
        if config.vpn_interface.strip() and not _IFACE_RE.match(config.vpn_interface.strip()):
            errors.append(
                tr.t("wizard_err_iface_invalid", field="VPN_INTERFACE", value=config.vpn_interface)
            )

    if mode == "master":
        token = config.telegram_bot_token.strip()
        if not token or token in _PLACEHOLDER_TOKENS or not _TG_TOKEN_RE.match(token):
            errors.append(tr.t("wizard_err_tg_token_invalid"))

        raw_chats = [c.strip() for c in config.telegram_allowed_chat_ids.split(",") if c.strip()]
        if not raw_chats or not all(c.lstrip("-").isdigit() for c in raw_chats):
            errors.append(tr.t("wizard_err_tg_chat_ids_invalid"))

        lang_norm = config.bot_lang.strip().lower()
        if lang_norm not in SUPPORTED_LANGS:
            errors.append(tr.t("wizard_err_bot_lang_invalid", value=config.bot_lang))

        gf_pw = config.grafana_admin_password.strip()
        if not gf_pw or gf_pw.lower() in _PLACEHOLDER_PASSWORDS or len(gf_pw) < 8:
            errors.append(tr.t("wizard_err_grafana_password"))

        if config.app_service_name.strip() and not _UNIT_RE.match(config.app_service_name.strip()):
            errors.append(
                tr.t(
                    "wizard_err_service_name_invalid",
                    field="APP_SERVICE_NAME",
                    value=config.app_service_name,
                )
            )
        _validate_unit_csv(errors, tr, config.monitored_services, "MONITORED_SERVICES")

    if mode == "worker":
        _validate_ssh_block(
            errors,
            tr,
            target_label=tr.t("wizard_target_worker"),
            host=config.worker_host,
            host_field="WORKER_HOST",
            port=config.worker_port,
            raw_port=config._raw_worker_port,
            port_field="WORKER_PORT",
            user=config.worker_user,
            user_field="WORKER_USER",
            key_path=config.worker_ssh_key_path,
            key_field="WORKER_SSH_KEY_PATH",
            password=config.worker_password,
        )
        if config.worker_vpn_interface.strip() and not _IFACE_RE.match(
            config.worker_vpn_interface.strip()
        ):
            errors.append(
                tr.t(
                    "wizard_err_iface_invalid",
                    field="WORKER_VPN_INTERFACE",
                    value=config.worker_vpn_interface,
                )
            )
        if not _NODE_NAME_RE.match(config.worker_node_name.strip()):
            errors.append(
                tr.t("wizard_err_worker_node_name", value=config.worker_node_name)
            )
        if not (1 <= config.worker_node_exporter_port <= 65535):
            errors.append(
                tr.t(
                    "wizard_err_port_range",
                    field="WORKER_NODE_EXPORTER_PORT",
                    value=config._raw_worker_exporter_port or config.worker_node_exporter_port,
                )
            )
        _validate_unit_csv(
            errors, tr, config.worker_monitored_services, "WORKER_MONITORED_SERVICES"
        )

        # If Master host is supplied for automatic target registration, validate Master SSH too
        if config.vds_host.strip():
            if config.vds_host.strip().lower() == config.worker_host.strip().lower():
                errors.append(
                    tr.t("wizard_err_worker_same_host", host=config.vds_host.strip())
                )
            _validate_ssh_block(
                errors,
                tr,
                target_label=tr.t("wizard_target_master"),
                host=config.vds_host,
                host_field="VDS_HOST",
                port=config.vds_port,
                raw_port=config._raw_vds_port,
                port_field="VDS_PORT",
                user=config.vds_user,
                user_field="VDS_USER",
                key_path=config.ssh_key_path,
                key_field="SSH_KEY_PATH",
                password=config.vds_password,
            )
            _validate_install_dir(errors, tr, config.install_dir)

    return errors
