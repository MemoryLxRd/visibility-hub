# SPDX-License-Identifier: MIT
# Copyright (c) 2026 MemoryLxRd

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Configuration for the Read-Only Telegram bot and Alertmanager webhook."""

    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_ALLOWED_CHAT_IDS: str = ""
    PROMETHEUS_URL: str = "http://127.0.0.1:9090"
    BOT_WEBHOOK_HOST: str = "127.0.0.1"
    BOT_WEBHOOK_PORT: int = 8081
    BOT_LANG: str = "ru"
    VPN_INTERFACE: str = ""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def allowed_chat_ids(self) -> set[int]:
        """Parse comma-separated chat IDs into a set of integers."""
        ids: set[int] = set()
        for part in self.TELEGRAM_ALLOWED_CHAT_IDS.split(","):
            cleaned = part.strip()
            if cleaned.lstrip("-").isdigit():
                ids.add(int(cleaned))
        return ids

    @property
    def lang(self) -> str:
        """Return normalized language code ('ru' or 'en')."""
        code = self.BOT_LANG.split("-")[0].lower()
        return code if code in {"ru", "en"} else "ru"

    @property
    def has_valid_token(self) -> bool:
        """Return True if a non-placeholder bot token is configured."""
        token = self.TELEGRAM_BOT_TOKEN.strip()
        return bool(token) and token != "your_bot_token_here"


settings = Settings()
