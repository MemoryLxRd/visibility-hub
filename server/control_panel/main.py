# SPDX-License-Identifier: MIT
# Copyright (c) 2026 MemoryLxRd

from __future__ import annotations

import asyncio
import json
import secrets
from pathlib import Path
from typing import Any

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse

from server.control_panel.config import BASE_DIR, settings
from server.control_panel.executor import (
    ActionError,
    execute_action,
    find_restart_action,
    list_allowed_actions,
    read_service_logs,
)

LOCALES_DIR = BASE_DIR / "locales"

app = FastAPI(title="Visibility Hub Control Panel", docs_url=None, redoc_url=None)


def verify_token(x_api_token: str | None = Header(default=None, alias="X-API-Token")) -> None:
    """Validate X-API-Token header using constant-time comparison."""
    expected = settings.CONTROL_PANEL_TOKEN
    if not x_api_token or not secrets.compare_digest(x_api_token, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Token")


def _load_locale(lang: str) -> dict[str, str]:
    """Load localization dictionary from locales/<lang>.json."""
    normalized = lang.split("-")[0].lower()
    if normalized not in {"ru", "en"}:
        raise HTTPException(status_code=404, detail="Unsupported locale")
    path: Path = LOCALES_DIR / f"{normalized}.json"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Locale file not found")
    return json.loads(path.read_text(encoding="utf-8-sig"))


@app.get("/api/health")
def api_health() -> dict[str, Any]:
    """Public health endpoint returning service status and mode."""
    return {
        "status": "ok",
        "dev_mode": settings.DEV_MODE,
        "default_lang": settings.DEFAULT_LANG,
        "grafana_url": settings.GRAFANA_URL.strip(),
        "vpn_interface": settings.VPN_INTERFACE.strip(),
    }


@app.get("/api/locales/{lang}")
def api_locales(lang: str) -> JSONResponse:
    """Return UI translation keys for the requested language."""
    return JSONResponse(content=_load_locale(lang))


@app.get("/api/actions", dependencies=[Depends(verify_token)])
def api_list_actions() -> dict[str, Any]:
    """Return all whitelisted control actions."""
    return {"actions": list_allowed_actions()}


@app.post("/api/actions/{action_id}", dependencies=[Depends(verify_token)])
def api_run_action(action_id: str) -> dict[str, Any]:
    """Execute a whitelisted control action."""
    try:
        return execute_action(action_id)
    except ActionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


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


@app.get("/api/overview", dependencies=[Depends(verify_token)])
async def api_overview() -> dict[str, Any]:
    """Read-only proxy to Prometheus returning services, VPN, CPU, RAM, and backup status."""
    vpn_iface = settings.VPN_INTERFACE.strip()
    grafana_url = settings.GRAFANA_URL.strip()

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            vpn_expr = f'node_network_up{{device="{vpn_iface}"}}' if vpn_iface else ""
            tasks = [
                _prom_query(client, 'node_systemd_unit_state{state="active"}'),
                _prom_query(client, vpn_expr) if vpn_expr else asyncio.sleep(0, result=[]),
                _prom_query(client, '100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[1m])) * 100)'),
                _prom_query(client, "node_memory_MemTotal_bytes"),
                _prom_query(client, "node_memory_MemAvailable_bytes"),
                _prom_query(client, "time() - backup_last_success_timestamp"),
            ]
            services_raw, vpn_raw, cpu_raw, mem_total_raw, mem_avail_raw, backup_raw = (
                await asyncio.gather(*tasks)
            )

            if settings.DEV_MODE:
                if not vpn_raw and vpn_iface:
                    vpn_raw = await _prom_query(
                        client, f'mock_vpn_interface_up{{interface="{vpn_iface}"}}'
                    )
                if not cpu_raw:
                    cpu_raw = await _prom_query(client, "avg(mock_node_cpu_usage)")
    except httpx.HTTPError as exc:
        return {
            "prometheus_ok": False,
            "error": str(exc),
            "grafana_url": grafana_url,
            "vpn": {"interface": vpn_iface, "up": None},
            "system": {
                "cpu_percent": None,
                "ram_percent": None,
                "ram_used_mb": None,
                "ram_total_mb": None,
            },
            "backup": {"status": "not_configured", "age_hours": None},
            "services": [],
        }

    services: list[dict[str, Any]] = []
    for item in services_raw:
        lbl = item.get("metric", {})
        name = str(lbl.get("name") or "unknown")
        node = str(lbl.get("node") or lbl.get("instance") or "")
        project = str(lbl.get("project") or "")
        active = _metric_value(item) == 1.0
        services.append(
            {
                "name": name,
                "node": node,
                "project": project,
                "active": active,
                "restart_action": find_restart_action(name),
            }
        )
    services.sort(key=lambda s: (s["name"], s["node"]))

    vpn_up: bool | None = None
    if vpn_raw:
        vpn_up = _metric_value(vpn_raw[0]) == 1.0

    cpu_percent: float | None = None
    if cpu_raw:
        cpu_percent = round(max(0.0, min(100.0, _metric_value(cpu_raw[0]))), 1)

    ram_percent: float | None = None
    ram_used_mb: float | None = None
    ram_total_mb: float | None = None
    if mem_total_raw and mem_avail_raw:
        total_bytes = _metric_value(mem_total_raw[0])
        avail_bytes = _metric_value(mem_avail_raw[0])
        if total_bytes > 0:
            used_bytes = max(0.0, total_bytes - avail_bytes)
            ram_total_mb = round(total_bytes / (1024 * 1024), 1)
            ram_used_mb = round(used_bytes / (1024 * 1024), 1)
            ram_percent = round((used_bytes / total_bytes) * 100.0, 1)

    backup_status = "not_configured"
    backup_age_hours: float | None = None
    if backup_raw:
        max_age = max(_metric_value(item) for item in backup_raw)
        backup_age_hours = round(max(0.0, max_age) / 3600.0, 1)
        backup_status = "overdue" if max_age > 90000 else "ok"

    return {
        "prometheus_ok": True,
        "error": None,
        "grafana_url": grafana_url,
        "vpn": {"interface": vpn_iface, "up": vpn_up},
        "system": {
            "cpu_percent": cpu_percent,
            "ram_percent": ram_percent,
            "ram_used_mb": ram_used_mb,
            "ram_total_mb": ram_total_mb,
        },
        "backup": {"status": backup_status, "age_hours": backup_age_hours},
        "services": services,
    }


@app.get("/api/services/{service_name}/logs", dependencies=[Depends(verify_token)])
def api_service_logs(service_name: str) -> dict[str, Any]:
    """Return recent journalctl lines for a systemd service."""
    try:
        return read_service_logs(service_name)
    except ActionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


HTML_TEMPLATE = """<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Visibility Hub</title>
  <style>
    :root {
      --bg: #0d1117;
      --panel: #161b22;
      --panel-alt: #1c2128;
      --border: #30363d;
      --text: #e6edf3;
      --muted: #8b949e;
      --accent: #2f81f7;
      --ok: #3fb950;
      --warn: #d29922;
      --err: #f85149;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 16px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      font-size: 14px;
    }
    .container { max-width: 1080px; margin: 0 auto; display: grid; gap: 12px; }
    .header {
      display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;
      background: var(--panel); border: 1px solid var(--border);
      border-radius: 8px; padding: 12px 16px;
    }
    .brand { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
    .title { font-size: 1.1rem; font-weight: 600; margin: 0; }
    .header-controls { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
    .badge {
      font-size: 0.78rem; padding: 3px 9px; border-radius: 999px;
      background: #21262d; color: var(--muted); border: 1px solid var(--border);
      font-weight: 500;
    }
    .badge.ok { color: var(--ok); border-color: rgba(63, 185, 80, 0.4); background: rgba(35, 134, 54, 0.15); }
    .badge.err { color: var(--err); border-color: rgba(248, 81, 73, 0.4); background: rgba(218, 54, 51, 0.15); }
    .badge.warn { color: var(--warn); border-color: rgba(210, 153, 34, 0.4); background: rgba(210, 153, 34, 0.15); }
    .card {
      background: var(--panel); border: 1px solid var(--border);
      border-radius: 8px; padding: 12px 16px;
    }
    .hidden { display: none !important; }
    .auth-row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
    input[type="password"] {
      flex: 1; min-width: 220px; padding: 7px 10px;
      background: var(--bg); color: var(--text);
      border: 1px solid var(--border); border-radius: 6px; font-size: 0.9rem;
    }
    button, a.btn-link {
      padding: 6px 12px; border: 1px solid var(--border);
      border-radius: 6px; background: #21262d; color: var(--text);
      cursor: pointer; font-weight: 500; font-size: 0.85rem;
      text-decoration: none; display: inline-flex; align-items: center; gap: 6px;
    }
    button:hover:not(:disabled), a.btn-link:hover { border-color: var(--accent); }
    a.btn-grafana {
      background: transparent;
      border: 1px solid #d97706;
      color: #f59e0b;
      padding: 4px 10px;
      font-size: 0.8rem;
    }
    a.btn-grafana:hover {
      border-color: #f59e0b;
      background: rgba(245, 158, 11, 0.12);
    }
    button:disabled { opacity: 0.45; cursor: not-allowed; }
    button.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
    button.sm { padding: 4px 10px; font-size: 0.8rem; }
    button.lang-active { border-color: var(--accent); color: #fff; }
    .metrics-bar {
      display: flex; flex-wrap: wrap; gap: 10px; align-items: center; justify-content: space-between;
      background: var(--panel); border: 1px solid var(--border);
      border-radius: 8px; padding: 10px 16px;
    }
    .metrics-items { display: flex; flex-wrap: wrap; gap: 16px; align-items: center; }
    .metric-pill { display: inline-flex; align-items: center; gap: 6px; font-size: 0.88rem; }
    .metric-label { color: var(--muted); }
    .metric-val { font-weight: 600; font-variant-numeric: tabular-nums; }
    .metric-val.ok { color: var(--ok); }
    .metric-val.err { color: var(--err); }
    .metric-val.warn { color: var(--warn); }
    .section-head {
      display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px;
    }
    .section-title { margin: 0; font-size: 0.95rem; font-weight: 600; }
    .services-list { display: grid; gap: 8px; }
    .service-row {
      display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap;
      padding: 10px 12px; border-radius: 6px;
      background: var(--panel-alt); border: 1px solid var(--border);
    }
    .service-info { display: flex; align-items: center; gap: 10px; min-width: 0; }
    .dot {
      width: 12px; height: 12px; border-radius: 50%; flex-shrink: 0;
      box-shadow: 0 0 6px currentColor;
    }
    .dot.up { background: var(--ok); color: var(--ok); }
    .dot.down { background: var(--err); color: var(--err); }
    .service-name { font-weight: 600; font-size: 0.92rem; word-break: break-all; }
    .service-meta { font-size: 0.78rem; color: var(--muted); }
    .service-actions { display: flex; gap: 6px; flex-shrink: 0; }
    .logs-box {
      margin: 0; padding: 12px; border-radius: 6px;
      background: var(--bg); border: 1px solid var(--border);
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.82rem; line-height: 1.45;
      height: 280px; overflow-y: auto; white-space: pre-wrap; word-break: break-word;
    }
    .status-msg { font-size: 0.82rem; color: var(--muted); margin-top: 6px; }
    .status-msg.ok { color: var(--ok); }
    .status-msg.err { color: var(--err); }
    .footer { text-align: center; color: var(--muted); font-size: 0.78rem; padding: 2px 0; }
  </style>
</head>
<body>
  <div class="container">
    <div class="header">
      <div class="brand">
        <h1 class="title" id="app-title">Visibility Hub</h1>
        <span class="badge" id="mode-badge">...</span>
        <span class="badge" id="auth-badge">...</span>
      </div>
      <div class="header-controls">
        <button type="button" class="sm hidden" id="toggle-auth-btn" onclick="toggleAuthBar()"></button>
        <button type="button" class="sm" id="lang-ru" onclick="setLang('ru')">RU</button>
        <button type="button" class="sm" id="lang-en" onclick="setLang('en')">EN</button>
        <a class="btn-link btn-grafana hidden" id="grafana-link" href="#" target="_blank" rel="noopener noreferrer">Grafana ↗</a>
      </div>
    </div>

    <div class="card" id="auth-bar">
      <div class="auth-row">
        <span id="token-label" style="color: var(--muted); font-size: 0.85rem;"></span>
        <input type="password" id="token-input" />
        <button type="button" class="primary sm" id="save-btn" onclick="saveToken()"></button>
        <button type="button" class="sm" id="clear-btn" onclick="clearToken()"></button>
      </div>
      <div class="status-msg" id="auth-status-line"></div>
    </div>

    <div class="metrics-bar" id="metrics-bar">
      <div class="metrics-items">
        <div class="metric-pill">
          <span class="metric-label" id="lbl-cpu">CPU:</span>
          <span class="metric-val" id="val-cpu">—</span>
        </div>
        <div class="metric-pill">
          <span class="metric-label" id="lbl-ram">RAM:</span>
          <span class="metric-val" id="val-ram">—</span>
        </div>
        <div class="metric-pill">
          <span class="metric-label" id="lbl-vpn">VPN:</span>
          <span class="metric-val" id="val-vpn">—</span>
        </div>
        <div class="metric-pill">
          <span class="metric-label" id="lbl-backups">Backups:</span>
          <span class="metric-val" id="val-backups">—</span>
        </div>
      </div>
      <button type="button" class="sm" id="refresh-btn" onclick="loadOverview()"></button>
    </div>

    <div class="card">
      <div class="section-head">
        <h2 class="section-title" id="services-title"></h2>
        <span class="status-msg" id="status-line" style="margin: 0;"></span>
      </div>
      <div class="services-list" id="services-list"></div>
    </div>

    <div class="card">
      <div class="section-head">
        <h2 class="section-title" id="logs-title"></h2>
        <div style="display: flex; gap: 6px;">
          <button type="button" class="sm" id="copy-logs-btn" onclick="copyLogs()"></button>
          <button type="button" class="sm" id="clear-logs-btn" onclick="clearLogs()"></button>
        </div>
      </div>
      <pre class="logs-box" id="output-box"></pre>
    </div>

    <div class="footer">Visibility Hub &bull; MemoryLxRd</div>
  </div>

  <script>
    const TOKEN_KEY = "vhub_control_token";
    const LANG_KEY = "vhub_control_lang";
    const SUPPORTED_LANGS = ["ru", "en"];

    let t = {};
    let currentLang = (sessionStorage.getItem(LANG_KEY) || "ru").split("-")[0].toLowerCase();
    if (!SUPPORTED_LANGS.includes(currentLang)) currentLang = "ru";
    let devMode = false;
    let isAuthorized = false;
    let lastOverview = null;

    function getToken() {
      return sessionStorage.getItem(TOKEN_KEY) || "";
    }

    function setStatus(msg, cls = "") {
      const el = document.getElementById("status-line");
      el.textContent = msg;
      el.className = "status-msg " + cls;
    }

    function setAuthState(ok, msg = "") {
      isAuthorized = ok;
      const badge = document.getElementById("auth-badge");
      const bar = document.getElementById("auth-bar");
      const toggleBtn = document.getElementById("toggle-auth-btn");
      const authMsg = document.getElementById("auth-status-line");
      if (ok) {
        badge.textContent = t.cp_auth_ok || "Authorized";
        badge.className = "badge ok";
        bar.classList.add("hidden");
        toggleBtn.classList.remove("hidden");
        authMsg.textContent = "";
      } else {
        badge.textContent = t.cp_auth_required || "Token required";
        badge.className = "badge err";
        bar.classList.remove("hidden");
        toggleBtn.classList.add("hidden");
        authMsg.textContent = msg;
        authMsg.className = msg ? "status-msg err" : "status-msg";
      }
    }

    function toggleAuthBar() {
      document.getElementById("auth-bar").classList.toggle("hidden");
    }

    function applyTranslations() {
      document.title = t.app_title || "Visibility Hub";
      document.getElementById("app-title").textContent = t.app_title || "Visibility Hub";
      document.getElementById("mode-badge").textContent = devMode ? (t.cp_mode_dev || "") : (t.cp_mode_prod || "");
      document.getElementById("token-label").textContent = t.cp_token_label || "";
      document.getElementById("token-input").placeholder = t.cp_token_placeholder || "";
      document.getElementById("save-btn").textContent = t.cp_token_save || "";
      document.getElementById("clear-btn").textContent = t.cp_token_clear || "";
      document.getElementById("toggle-auth-btn").textContent = t.cp_auth_change || "Token";
      document.getElementById("grafana-link").textContent = (t.cp_grafana_link || "Grafana") + " ↗";
      document.getElementById("refresh-btn").textContent = t.cp_refresh || "Refresh";
      document.getElementById("lbl-cpu").textContent = (t.cp_metric_cpu || "CPU") + ":";
      document.getElementById("lbl-ram").textContent = (t.cp_metric_ram || "RAM") + ":";
      document.getElementById("lbl-backups").textContent = (t.cp_metric_backups || "Backups") + ":";
      document.getElementById("services-title").textContent = t.cp_services_title || "Services";
      document.getElementById("logs-title").textContent = t.cp_logs_title || "Logs";
      document.getElementById("copy-logs-btn").textContent = t.cp_btn_copy || "Copy";
      document.getElementById("clear-logs-btn").textContent = t.cp_btn_clear || "Clear";

      document.getElementById("lang-ru").className = "sm" + (currentLang === "ru" ? " lang-active" : "");
      document.getElementById("lang-en").className = "sm" + (currentLang === "en" ? " lang-active" : "");

      setAuthState(isAuthorized, isAuthorized ? "" : (getToken() ? (t.cp_status_unauthorized || "") : ""));
      const out = document.getElementById("output-box");
      if (!out.dataset.hasOutput) {
        out.textContent = t.cp_logs_empty || "";
      }
      if (lastOverview) renderOverview(lastOverview);
    }

    async function setLang(lang) {
      const normalized = (lang || "ru").split("-")[0].toLowerCase();
      currentLang = SUPPORTED_LANGS.includes(normalized) ? normalized : "ru";
      sessionStorage.setItem(LANG_KEY, currentLang);
      try {
        const res = await fetch("/api/locales/" + encodeURIComponent(currentLang));
        if (res.ok) {
          t = await res.json();
        } else {
          setStatus("Locale load error: HTTP " + res.status, "err");
        }
      } catch (err) {
        setStatus("Locale load error: " + String(err), "err");
      }
      applyTranslations();
    }

    function saveToken() {
      const val = document.getElementById("token-input").value.trim();
      sessionStorage.setItem(TOKEN_KEY, val);
      loadOverview();
    }

    function clearToken() {
      sessionStorage.removeItem(TOKEN_KEY);
      document.getElementById("token-input").value = "";
      document.getElementById("services-list").innerHTML = "";
      lastOverview = null;
      setAuthState(false, "");
      setStatus("");
    }

    function renderOverview(data) {
      lastOverview = data;
      const gLink = document.getElementById("grafana-link");
      if (data.grafana_url) {
        gLink.href = data.grafana_url;
        gLink.classList.remove("hidden");
      }

      const sys = data.system || {};
      const cpuEl = document.getElementById("val-cpu");
      cpuEl.textContent = sys.cpu_percent !== null && sys.cpu_percent !== undefined ? sys.cpu_percent + "%" : "—";
      cpuEl.className = "metric-val" + (sys.cpu_percent > 85 ? " err" : "");

      const ramEl = document.getElementById("val-ram");
      if (sys.ram_percent !== null && sys.ram_percent !== undefined) {
        ramEl.textContent = sys.ram_percent + "%";
        ramEl.title = sys.ram_used_mb !== null ? `${sys.ram_used_mb} / ${sys.ram_total_mb} MB` : "";
        ramEl.className = "metric-val" + (sys.ram_percent > 90 ? " err" : "");
      } else {
        ramEl.textContent = "—";
        ramEl.title = "";
        ramEl.className = "metric-val";
      }

      const vpn = data.vpn || {};
      const vpnLabel = document.getElementById("lbl-vpn");
      vpnLabel.textContent = (t.cp_metric_vpn || "VPN") + (vpn.interface ? ` (${vpn.interface})` : "") + ":";
      const vpnEl = document.getElementById("val-vpn");
      if (vpn.up === true) {
        vpnEl.textContent = t.status_up || "UP";
        vpnEl.className = "metric-val ok";
      } else if (vpn.up === false) {
        vpnEl.textContent = t.status_down || "DOWN";
        vpnEl.className = "metric-val err";
      } else {
        vpnEl.textContent = "—";
        vpnEl.className = "metric-val";
      }

      const bkp = data.backup || {};
      const bkpEl = document.getElementById("val-backups");
      if (bkp.status === "ok") {
        bkpEl.textContent = (t.cp_backup_ok || "OK") + (bkp.age_hours !== null ? ` (${bkp.age_hours}h)` : "");
        bkpEl.className = "metric-val ok";
      } else if (bkp.status === "overdue") {
        bkpEl.textContent = (t.cp_backup_overdue || "Overdue") + (bkp.age_hours !== null ? ` (${bkp.age_hours}h)` : "");
        bkpEl.className = "metric-val warn";
      } else {
        bkpEl.textContent = t.cp_backup_not_connected || "Not connected";
        bkpEl.className = "metric-val";
      }

      const listEl = document.getElementById("services-list");
      listEl.innerHTML = "";
      if (!data.prometheus_ok) {
        setStatus((t.cp_prom_error || "Prometheus error") + (data.error ? `: ${data.error}` : ""), "err");
        return;
      }

      const services = data.services || [];
      if (services.length === 0) {
        const empty = document.createElement("div");
        empty.className = "status-msg";
        empty.textContent = t.cp_services_empty || "";
        listEl.appendChild(empty);
        return;
      }

      for (const svc of services) {
        const row = document.createElement("div");
        row.className = "service-row";

        const info = document.createElement("div");
        info.className = "service-info";

        const dot = document.createElement("span");
        dot.className = "dot " + (svc.active ? "up" : "down");

        const textWrap = document.createElement("div");
        const nameEl = document.createElement("div");
        nameEl.className = "service-name";
        nameEl.textContent = svc.name;
        textWrap.appendChild(nameEl);

        const metaParts = [svc.node, svc.project].filter(Boolean);
        if (metaParts.length > 0) {
          const metaEl = document.createElement("div");
          metaEl.className = "service-meta";
          metaEl.textContent = metaParts.join(" • ");
          textWrap.appendChild(metaEl);
        }

        info.appendChild(dot);
        info.appendChild(textWrap);

        const actions = document.createElement("div");
        actions.className = "service-actions";

        const logsBtn = document.createElement("button");
        logsBtn.type = "button";
        logsBtn.className = "sm";
        logsBtn.textContent = t.cp_btn_logs || "Logs";
        logsBtn.onclick = () => fetchServiceLogs(svc.name);

        const restartBtn = document.createElement("button");
        restartBtn.type = "button";
        restartBtn.className = "sm";
        restartBtn.textContent = t.cp_btn_restart || "Restart";
        if (svc.restart_action) {
          restartBtn.onclick = () => runAction(svc.restart_action);
        } else {
          restartBtn.disabled = true;
          restartBtn.title = t.cp_restart_disabled_hint || "";
        }

        actions.appendChild(logsBtn);
        actions.appendChild(restartBtn);
        row.appendChild(info);
        row.appendChild(actions);
        listEl.appendChild(row);
      }
      setStatus(t.cp_status_ready || "Ready", "ok");
    }

    async function loadOverview() {
      const token = getToken();
      if (!token) {
        setAuthState(false, "");
        return;
      }
      try {
        const res = await fetch("/api/overview", { headers: { "X-API-Token": token } });
        if (res.status === 401) {
          document.getElementById("services-list").innerHTML = "";
          setAuthState(false, t.cp_status_unauthorized || "Unauthorized");
          return;
        }
        const data = await res.json();
        setAuthState(true);
        renderOverview(data);
      } catch (err) {
        setStatus(String(err), "err");
      }
    }

    function writeOutput(text) {
      const out = document.getElementById("output-box");
      out.dataset.hasOutput = "1";
      out.textContent = text;
      out.scrollTop = out.scrollHeight;
    }

    async function fetchServiceLogs(serviceName) {
      const token = getToken();
      setStatus(t.cp_status_running || "Executing...");
      const res = await fetch("/api/services/" + encodeURIComponent(serviceName) + "/logs", {
        headers: { "X-API-Token": token }
      });
      const body = await res.json();
      if (!res.ok) {
        setStatus(body.detail || "Error", "err");
        writeOutput(JSON.stringify(body, null, 2));
        return;
      }
      setStatus(t.cp_status_ready || "Ready", "ok");
      writeOutput(body.output || "");
    }

    async function runAction(actionId) {
      const token = getToken();
      setStatus(t.cp_status_running || "Executing...");
      const res = await fetch("/api/actions/" + encodeURIComponent(actionId), {
        method: "POST",
        headers: { "X-API-Token": token }
      });
      const body = await res.json();
      if (!res.ok) {
        setStatus(body.detail || "Error", "err");
        writeOutput(JSON.stringify(body, null, 2));
        return;
      }
      setStatus(t.cp_status_ready || "Ready", "ok");
      writeOutput(body.output || "");
      await loadOverview();
    }

    async function copyLogs() {
      const out = document.getElementById("output-box");
      if (!out.textContent) return;
      try {
        await navigator.clipboard.writeText(out.textContent);
        const btn = document.getElementById("copy-logs-btn");
        const prev = btn.textContent;
        btn.textContent = t.cp_copied || "Copied";
        setTimeout(() => { btn.textContent = prev; }, 1200);
      } catch (_) {}
    }

    function clearLogs() {
      const out = document.getElementById("output-box");
      delete out.dataset.hasOutput;
      out.textContent = t.cp_logs_empty || "";
    }

    (async () => {
      document.getElementById("token-input").value = getToken();
      try {
        const h = await fetch("/api/health").then(r => r.json());
        devMode = !!h.dev_mode;
        if (h.grafana_url) {
          const gLink = document.getElementById("grafana-link");
          gLink.href = h.grafana_url;
          gLink.classList.remove("hidden");
        }
        if (h.vpn_interface) {
          document.getElementById("lbl-vpn").textContent = `VPN (${h.vpn_interface}):`;
        }
        if (!sessionStorage.getItem(LANG_KEY) && h.default_lang) {
          const norm = h.default_lang.split("-")[0].toLowerCase();
          if (SUPPORTED_LANGS.includes(norm)) currentLang = norm;
        }
      } catch (_) {}
      await setLang(currentLang);
      if (getToken()) {
        await loadOverview();
      }
    })();
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    """Serve the lightweight dark-theme Control Panel SPA."""
    return HTMLResponse(content=HTML_TEMPLATE)
