# SPDX-License-Identifier: MIT
# Copyright (c) 2026 MemoryLxRd

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent


class Settings(BaseSettings):
    """Configuration for the isolated Control Panel service."""

    CONTROL_PANEL_HOST: str = "127.0.0.1"
    CONTROL_PANEL_PORT: int = 8080
    CONTROL_PANEL_TOKEN: str = "change_me_control_panel_token"
    DEV_MODE: bool = False
    DEFAULT_LANG: str = "ru"
    APP_SERVICE_NAME: str = "app.service"
    SECONDARY_SERVICE_NAME: str = "secondary-app.service"
    MONITORED_SERVICES: str = ""
    BACKUP_SCRIPT_PATH: str = "/opt/visibility-hub/scripts/backup_app.sh"
    MOCK_EXPORTER_URL: str = "http://127.0.0.1:9100"
    PROMETHEUS_URL: str = "http://127.0.0.1:9091"
    GRAFANA_URL: str = ""
    VPN_INTERFACE: str = "amn0"

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
