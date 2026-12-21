# SPDX-License-Identifier: MIT
# Copyright (c) 2026 MemoryLxRd

"""Localization loader backed strictly by locales/ru.json and locales/en.json."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from wizard.paths import get_locales_dir

SUPPORTED_LANGS: tuple[str, ...] = ("ru", "en")
DEFAULT_LANG: str = "ru"


def normalize_lang(lang: str | None) -> str:
    """Normalize a locale string to 'ru' or 'en'."""
    if not lang:
        return DEFAULT_LANG
    code = lang.strip().split("-")[0].split("_")[0].lower()
    return code if code in SUPPORTED_LANGS else DEFAULT_LANG


class Translator:
    """Dictionary-backed UI text lookup with safe format interpolation."""

    def __init__(self, lang: str = DEFAULT_LANG, locales_dir: Path | None = None) -> None:
        self.lang = normalize_lang(lang)
        self.locales_dir = locales_dir or get_locales_dir()
        self._strings = self._load_strings(self.lang)

    def _load_strings(self, lang: str) -> dict[str, str]:
        candidates = [
            self.locales_dir / f"{lang}.json",
            self.locales_dir / f"{DEFAULT_LANG}.json",
            self.locales_dir / "en.json",
        ]
        for path in candidates:
            if path.is_file():
                raw = json.loads(path.read_text(encoding="utf-8-sig"))
                return {str(k): str(v) for k, v in raw.items()}
        raise FileNotFoundError(str(self.locales_dir / f"{lang}.json"))

    def set_lang(self, lang: str) -> None:
        """Switch active language and reload dictionary."""
        normalized = normalize_lang(lang)
        if normalized != self.lang:
            self.lang = normalized
            self._strings = self._load_strings(normalized)

    def t(self, key: str, **kwargs: Any) -> str:
        """Return localized string for key with optional named format args."""
        template = self._strings.get(key, key)
        if not kwargs:
            return template
        try:
            return template.format(**kwargs)
        except (KeyError, ValueError, IndexError):
            return template

    def yes_tokens(self) -> set[str]:
        """Return localized affirmative confirmation tokens."""
        raw = self.t("wizard_prompt_yes_tokens")
        return {tok.strip().lower() for tok in raw.split(",") if tok.strip()}
