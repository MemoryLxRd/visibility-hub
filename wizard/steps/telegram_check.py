# SPDX-License-Identifier: MIT
# Copyright (c) 2026 MemoryLxRd

"""Direct Telegram Bot API verification via httpx POST sendMessage."""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from wizard.i18n import Translator


@dataclass(slots=True)
class TelegramCheckResult:
    """Result of sending a test message through Telegram Bot API."""

    ok: bool
    sent_count: int
    message: str


def parse_chat_ids(raw: str) -> list[str]:
    """Parse comma-separated Telegram chat IDs into normalized strings."""
    result: list[str] = []
    for part in raw.split(","):
        cleaned = part.strip()
        if cleaned and cleaned.lstrip("-").isdigit() and cleaned not in result:
            result.append(cleaned)
    return result


def send_telegram_message(
    bot_token: str,
    chat_id: str | int,
    text: str,
    tr: Translator | None = None,
    timeout: float = 10.0,
) -> tuple[bool, str]:
    """Send a single text message via Telegram Bot API sendMessage."""
    token = bot_token.strip()
    cid = str(chat_id).strip()
    url = f"https://api.telegram.org/bot{token}/sendMessage"

    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(
                url,
                json={"chat_id": int(cid), "text": text},
            )
            try:
                payload = resp.json()
            except ValueError:
                payload = {}

            if resp.status_code != 200 or not payload.get("ok"):
                desc = str(payload.get("description") or resp.text[:160] or resp.reason_phrase)
                msg = (
                    tr.t(
                        "wizard_tg_check_api_error",
                        chat_id=cid,
                        status=resp.status_code,
                        description=desc,
                    )
                    if tr is not None
                    else f"Telegram API error for chat_id={cid} (HTTP {resp.status_code}): {desc}"
                )
                return False, msg
    except httpx.HTTPError as exc:
        safe_err = str(exc).replace(token, "***") if token else str(exc)
        msg = (
            tr.t("wizard_tg_check_network_error", error=safe_err)
            if tr is not None
            else f"Network error sending Telegram message: {safe_err}"
        )
        return False, msg

    return True, ""


def send_telegram_messages(
    bot_token: str,
    allowed_chat_ids: str,
    text: str,
    tr: Translator,
    timeout: float = 10.0,
) -> TelegramCheckResult:
    """Send a text message to all valid chat IDs in allowed_chat_ids."""
    token = bot_token.strip()
    chat_ids = parse_chat_ids(allowed_chat_ids)
    if not chat_ids:
        return TelegramCheckResult(
            ok=False,
            sent_count=0,
            message=tr.t("wizard_tg_check_no_chats"),
        )

    sent = 0
    for cid in chat_ids:
        ok, err_msg = send_telegram_message(token, cid, text, tr=tr, timeout=timeout)
        if not ok:
            return TelegramCheckResult(
                ok=False,
                sent_count=sent,
                message=err_msg,
            )
        sent += 1

    return TelegramCheckResult(
        ok=True,
        sent_count=sent,
        message=tr.t("wizard_tg_check_ok", count=sent),
    )


def check_telegram(
    bot_token: str,
    allowed_chat_ids: str,
    tr: Translator,
    timeout: float = 10.0,
) -> TelegramCheckResult:
    """Verify bot token and chat IDs by sending a localized test message."""
    return send_telegram_messages(
        bot_token=bot_token,
        allowed_chat_ids=allowed_chat_ids,
        text=tr.t("wizard_tg_test_message"),
        tr=tr,
        timeout=timeout,
    )
