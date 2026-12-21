# SPDX-License-Identifier: MIT
# Copyright (c) 2026 MemoryLxRd

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
from contextlib import asynccontextmanager
from typing import Any

import httpx
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import BotCommand, KeyboardButton, Message, ReplyKeyboardMarkup
from fastapi import FastAPI, Request

from server.telegram_bot.config import BASE_DIR, settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("visibility_hub.telegram_bot")

LOCALES_DIR = BASE_DIR / "locales"


def load_locale(lang: str) -> dict[str, str]:
    """Load localization dictionary from locales/<lang>.json."""
    path = LOCALES_DIR / f"{lang}.json"
    if not path.is_file():
        path = LOCALES_DIR / "ru.json"
    return json.loads(path.read_text(encoding="utf-8-sig"))


def is_allowed_chat(chat_id: int) -> bool:
    """Strictly allow only configured chat IDs (cast to int) and log rejections."""
    cid = int(chat_id)
    allowed = settings.allowed_chat_ids
    if cid not in allowed:
        reason = "allowed_chat_ids is empty" if not allowed else "chat_id not in TELEGRAM_ALLOWED_CHAT_IDS"
        logger.warning("Rejected message from chat_id=%s: %s", cid, reason)
        return False
    logger.info("Accepted message from allowed chat_id=%s", cid)
    return True


async def _prom_query(client: httpx.AsyncClient, expr: str) -> list[dict[str, Any]]:
    """Run an instant PromQL query against Prometheus HTTP API."""
    url = f"{settings.PROMETHEUS_URL.rstrip('/')}/api/v1/query"
    resp = await client.get(url, params={"query": expr})
    resp.raise_for_status()
    payload = resp.json()
    return payload.get("data", {}).get("result", [])


def _metric_value(item: dict[str, Any], default: float = 0.0) -> float:
    """Safely extract a float sample value from a Prometheus instant query item."""
    val = item.get("value")
    if isinstance(val, (list, tuple)) and len(val) >= 2:
        try:
            return float(val[1])
        except (TypeError, ValueError):
            return default
    return default


def _sum_finite(items: list[dict[str, Any]]) -> float | None:
    """Sum all finite sample values in a Prometheus query result, or return None."""
    vals = [
        v
        for item in items
        if math.isfinite(v := _metric_value(item, math.nan))
    ]
    return sum(vals) if vals else None


def _first_finite(items: list[dict[str, Any]]) -> float | None:
    """Return the first finite sample value in a Prometheus query result, or None."""
    for item in items:
        v = _metric_value(item, math.nan)
        if math.isfinite(v):
            return v
    return None


def _format_resource_lines(
    t: dict[str, str],
    cpu_raw: list[dict[str, Any]],
    mem_total_raw: list[dict[str, Any]],
    mem_avail_raw: list[dict[str, Any]],
    disk_size_raw: list[dict[str, Any]],
    disk_avail_raw: list[dict[str, Any]],
    swap_total_raw: list[dict[str, Any]],
    swap_free_raw: list[dict[str, Any]],
    load1_raw: list[dict[str, Any]],
    load5_raw: list[dict[str, Any]],
    uptime_raw: list[dict[str, Any]],
) -> list[str]:
    """Format CPU, RAM, Disk /, conditional Swap (>5%), Load Average, and Uptime."""
    cpu_str = t["bot_status_na"]
    cpu_val = _first_finite(cpu_raw)
    if cpu_val is not None:
        cpu_str = f"{round(max(0.0, min(100.0, cpu_val)), 1):.1f}%"

    ram_str = t["bot_status_na"]
    total_bytes = _sum_finite(mem_total_raw)
    avail_bytes = _sum_finite(mem_avail_raw)
    if total_bytes is not None and avail_bytes is not None and total_bytes > 0 and avail_bytes >= 0:
        used_bytes = max(0.0, total_bytes - avail_bytes)
        used_mb = round(used_bytes / (1024 * 1024))
        total_mb = round(total_bytes / (1024 * 1024))
        ram_pct = round((used_bytes / total_bytes) * 100.0, 1)
        ram_str = t["bot_status_ram_value"].format(
            used_mb=used_mb,
            total_mb=total_mb,
            percent=f"{ram_pct:.1f}",
        )

    result = [t["bot_status_resources_line"].format(cpu=cpu_str, ram=ram_str)]

    disk_str = t["bot_status_na"]
    disk_size = _first_finite(disk_size_raw)
    disk_avail = _first_finite(disk_avail_raw)
    if disk_size is not None and disk_avail is not None and disk_size > 0 and disk_avail >= 0:
        disk_used = max(0.0, disk_size - disk_avail)
        used_gb = round(disk_used / (1024 ** 3), 1)
        total_gb = round(disk_size / (1024 ** 3), 1)
        disk_pct = round((disk_used / disk_size) * 100.0, 1)
        disk_str = t["bot_status_disk_value"].format(
            used_gb=f"{used_gb:.1f}",
            total_gb=f"{total_gb:.1f}",
            percent=f"{disk_pct:.1f}",
        )
    result.append(t["bot_status_disk_line"].format(disk=disk_str))

    swap_total = _first_finite(swap_total_raw)
    swap_free = _first_finite(swap_free_raw)
    if swap_total is not None and swap_free is not None and swap_total > 0 and swap_free >= 0:
        swap_used = max(0.0, swap_total - swap_free)
        swap_pct = (swap_used / swap_total) * 100.0
        if swap_pct > 5.0:
            result.append(t["bot_status_swap_line"].format(percent=f"{round(swap_pct, 1):.1f}"))

    load1 = _first_finite(load1_raw)
    load5 = _first_finite(load5_raw)
    load_str = f"{load1:.2f} / {load5:.2f}" if (load1 is not None and load5 is not None) else t["bot_status_na"]

    uptime_sec = _first_finite(uptime_raw)
    if uptime_sec is not None and uptime_sec >= 0:
        total_hours = int(uptime_sec // 3600)
        days, hours = divmod(total_hours, 24)
        uptime_str = t["bot_status_uptime_value"].format(days=days, hours=hours)
    else:
        uptime_str = t["bot_status_na"]
    result.append(t["bot_status_load_uptime_line"].format(load=load_str, uptime=uptime_str))

    return result


async def build_status_text() -> str:
    """Query Prometheus metrics and format a localized read-only status summary."""
    t = load_locale(settings.lang)
    vpn_iface = settings.VPN_INTERFACE.strip()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            (
                up_targets,
                services,
                vpn_device,
                vpn_up,
                backups,
                cpu_raw,
                mem_total_raw,
                mem_avail_raw,
                disk_size_raw,
                disk_avail_raw,
                swap_total_raw,
                swap_free_raw,
                load1_raw,
                load5_raw,
                uptime_raw,
            ) = await asyncio.gather(
                _prom_query(client, "up"),
                _prom_query(client, 'node_systemd_unit_state{state="active"}'),
                (
                    _prom_query(client, f'node_network_up{{device="{vpn_iface}"}}')
                    if vpn_iface
                    else asyncio.sleep(0, result=[])
                ),
                _prom_query(client, "mock_vpn_interface_up"),
                _prom_query(client, "(time() - backup_last_success_timestamp) / 3600"),
                _prom_query(
                    client,
                    '100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100)',
                ),
                _prom_query(client, "node_memory_MemTotal_bytes"),
                _prom_query(client, "node_memory_MemAvailable_bytes"),
                _prom_query(client, 'node_filesystem_size_bytes{mountpoint="/",fstype!="tmpfs"}'),
                _prom_query(client, 'node_filesystem_avail_bytes{mountpoint="/",fstype!="tmpfs"}'),
                _prom_query(client, "node_memory_SwapTotal_bytes"),
                _prom_query(client, "node_memory_SwapFree_bytes"),
                _prom_query(client, "node_load1"),
                _prom_query(client, "node_load5"),
                _prom_query(client, "time() - node_boot_time_seconds"),
            )
            vpn_hs = (
                await _prom_query(client, "mock_vpn_handshake_seconds")
                if vpn_up
                else []
            )
    except httpx.HTTPError as exc:
        return t["bot_status_error"].format(error=str(exc))

    if not any(
        [
            up_targets,
            services,
            vpn_device,
            vpn_up,
            backups,
            cpu_raw,
            mem_total_raw,
            mem_avail_raw,
            disk_size_raw,
            disk_avail_raw,
            swap_total_raw,
            swap_free_raw,
            load1_raw,
            load5_raw,
            uptime_raw,
        ]
    ):
        return t["bot_status_empty"]

    resource_lines = _format_resource_lines(
        t,
        cpu_raw,
        mem_total_raw,
        mem_avail_raw,
        disk_size_raw,
        disk_avail_raw,
        swap_total_raw,
        swap_free_raw,
        load1_raw,
        load5_raw,
        uptime_raw,
    )
    lines: list[str] = [
        t["bot_status_header"],
        "",
        t["bot_status_resources"],
        *[f"• {line}" for line in resource_lines],
        "",
    ]

    if up_targets:
        lines.append(t["bot_status_targets"])
        for item in up_targets:
            lbl = item.get("metric", {})
            val = _metric_value(item)
            state_txt = t["status_up"] if val == 1.0 else t["status_down"]
            lines.append(
                f"• {lbl.get('job', '?')} ({lbl.get('instance', '?')}): {state_txt}"
            )
        lines.append("")

    if services:
        lines.append(t["bot_status_systemd"])
        for item in services:
            lbl = item.get("metric", {})
            val = _metric_value(item)
            state_txt = t["status_up"] if val == 1.0 else t["status_down"]
            unit_name = str(lbl.get("name", "?")).removesuffix(".service")
            node_lbl = lbl.get("node") or lbl.get("instance")
            suffix = f" ({node_lbl})" if node_lbl else ""
            lines.append(f"• {unit_name}{suffix}: {state_txt}")
        lines.append("")

    if vpn_device:
        lines.append(t["bot_status_vpn"])
        for item in vpn_device:
            lbl = item.get("metric", {})
            val = _metric_value(item)
            state_txt = t["status_up"] if val == 1.0 else t["status_down"]
            dev = lbl.get("device", vpn_iface)
            lines.append(
                "• " + t["bot_status_vpn_device"].format(device=dev, state=state_txt)
            )
        lines.append("")
    elif vpn_up:
        hs_map = {
            (i.get("metric", {}).get("node"), i.get("metric", {}).get("interface")): (
                i["value"][1]
                if isinstance(i.get("value"), (list, tuple)) and len(i["value"]) >= 2
                else "?"
            )
            for i in vpn_hs
        }
        lines.append(t["bot_status_vpn"])
        for item in vpn_up:
            lbl = item.get("metric", {})
            node = lbl.get("node", "?")
            iface = lbl.get("interface", "?")
            val = _metric_value(item)
            state_txt = t["vpn_status_active"] if val == 1.0 else t["vpn_status_down"]
            hs = hs_map.get((node, iface), "?")
            lines.append(
                "• "
                + t["bot_status_vpn_line"].format(
                    node=node, interface=iface, state=state_txt, handshake=hs
                )
            )
        lines.append("")

    if backups:
        lines.append(t["bot_status_backups"])
        for item in backups:
            lbl = item.get("metric", {})
            hours = round(_metric_value(item), 1)
            lines.append(
                "• "
                + t["bot_status_backup_line"].format(
                    project=lbl.get("project", "?"), hours=hours
                )
            )

    return "\n".join(lines).strip()


async def build_alerts_text() -> str:
    """Query Prometheus /api/v1/alerts and format active alerts."""
    t = load_locale(settings.lang)
    url = f"{settings.PROMETHEUS_URL.rstrip('/')}/api/v1/alerts"
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            alerts = resp.json().get("data", {}).get("alerts", [])
    except httpx.HTTPError as exc:
        return t["bot_status_error"].format(error=str(exc))

    if not alerts:
        return t["bot_alerts_none"]

    lines = [t["bot_alerts_header"]]
    for alert in alerts:
        lbl = alert.get("labels", {})
        ann = alert.get("annotations", {})
        lines.append(
            "• "
            + t["bot_alert_item"].format(
                state=str(alert.get("state", "unknown")).upper(),
                name=lbl.get("alertname", "Alert"),
                severity=lbl.get("severity", "info"),
                summary=ann.get("summary") or ann.get("description") or "-",
            )
        )
    return "\n".join(lines)


def format_alertmanager_card(alert: dict[str, Any]) -> str:
    """Format a single Alertmanager alert into a localized notification card."""
    t = load_locale(settings.lang)
    status = str(alert.get("status", "firing")).lower()
    header = t["bot_webhook_resolved"] if status == "resolved" else t["bot_webhook_firing"]
    labels = alert.get("labels", {})
    annotations = alert.get("annotations", {})
    return t["bot_webhook_card"].format(
        header=header,
        name=labels.get("alertname", "Alert"),
        severity=labels.get("severity", "info"),
        description=annotations.get("description") or annotations.get("summary") or "-",
    )


dp = Dispatcher()


def get_main_keyboard() -> ReplyKeyboardMarkup:
    """Return persistent Read-Only reply keyboard with Status and Alerts buttons."""
    t = load_locale(settings.lang)
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(text=t["bot_btn_status"]),
                KeyboardButton(text=t["bot_btn_alerts"]),
            ]
        ],
        resize_keyboard=True,
    )


@dp.message(Command("start"))
async def cmd_start(message: Message) -> None:
    """Handle /start command in read-only mode for allowed chats."""
    if not is_allowed_chat(message.chat.id):
        return
    t = load_locale(settings.lang)
    await message.answer(t["bot_welcome"], reply_markup=get_main_keyboard())


@dp.message(Command("status"))
@dp.message(F.text == load_locale(settings.lang)["bot_btn_status"])
async def cmd_status(message: Message) -> None:
    """Handle /status command or status button by querying Prometheus API."""
    if not is_allowed_chat(message.chat.id):
        return
    text = await build_status_text()
    await message.answer(text, reply_markup=get_main_keyboard())


@dp.message(Command("alerts"))
@dp.message(F.text == load_locale(settings.lang)["bot_btn_alerts"])
async def cmd_alerts(message: Message) -> None:
    """Handle /alerts command or alerts button by listing active Prometheus alerts."""
    if not is_allowed_chat(message.chat.id):
        return
    text = await build_alerts_text()
    await message.answer(text, reply_markup=get_main_keyboard())


bot: Bot | None = Bot(token=settings.TELEGRAM_BOT_TOKEN) if settings.has_valid_token else None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Run aiogram polling alongside FastAPI when a valid bot token is set."""
    logger.info(
        "Loaded %d allowed Telegram chat_id(s) from configuration.",
        len(settings.allowed_chat_ids),
    )
    polling_task: asyncio.Task[Any] | None = None
    if bot is not None:
        logger.info("Starting Telegram bot polling (Read-Only mode)...")
        t = load_locale(settings.lang)
        try:
            await bot.set_my_commands(
                [
                    BotCommand(command="start", description=t["bot_cmd_start_desc"]),
                    BotCommand(command="status", description=t["bot_cmd_status_desc"]),
                    BotCommand(command="alerts", description=t["bot_cmd_alerts_desc"]),
                ]
            )
        except Exception as exc:
            logger.warning("Failed to register Telegram bot commands: %s", exc)
        polling_task = asyncio.create_task(dp.start_polling(bot, handle_signals=False))
    else:
        logger.warning(
            "TELEGRAM_BOT_TOKEN is not configured; webhook notifications will be logged to console."
        )
    try:
        yield
    finally:
        if polling_task is not None:
            polling_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await polling_task
        if bot is not None:
            await bot.session.close()


app = FastAPI(title="Visibility Hub Read-Only Telegram Bot", lifespan=lifespan)


@app.get("/api/health")
def api_health() -> dict[str, Any]:
    """Return health status of the bot webhook service."""
    return {
        "status": "ok",
        "polling_enabled": bot is not None,
        "lang": settings.lang,
    }


@app.post("/webhook/alerts")
async def webhook_alerts(request: Request) -> dict[str, Any]:
    """Receive Alertmanager webhook JSON and forward formatted alerts to allowed chats."""
    payload = await request.json()
    alerts = payload.get("alerts", [])
    sent = 0
    for alert in alerts:
        text = format_alertmanager_card(alert)
        if bot is None or not settings.allowed_chat_ids:
            logger.info("Alert notification (console fallback):\n%s", text)
            sent += 1
            continue
        for chat_id in settings.allowed_chat_ids:
            try:
                await bot.send_message(chat_id=chat_id, text=text)
                sent += 1
            except Exception as exc:
                logger.error("Failed to send alert to chat %s: %s", chat_id, exc)
    return {"status": "ok", "processed": len(alerts), "delivered": sent}
