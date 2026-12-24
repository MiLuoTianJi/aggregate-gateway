"""Sync the unified/exposed model catalog with cc-switch (local only).

- Legacy import (`import_to_cc_switch`): updates Codex catalog JSON + modelCatalog.
- Provider import (`import_provider_to_cc_switch`): inserts/updates dedicated
  "聚合网关" provider rows in cc-switch's SQLite database WITHOUT touching the
  user's currently active provider (`is_current` is never modified to 1) or any
  other provider.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import time
import uuid
from pathlib import Path

from .util import ProviderError

REASONING_LEVELS = ["low", "medium", "high", "xhigh", "max", "ultra"]

PROVIDER_ID = "aggregate-gateway-local"
SUPPORTED_APPS = ("codex", "claude", "opencode", "dsh")


def codex_catalog_path():
    root = os.environ.get("CODEX_HOME")
    return (Path(root).expanduser().resolve() if root else Path.home() / ".codex") / "cc-switch-model-catalog.json"


def cc_switch_db_path():
    env = os.environ.get("CC_SWITCH_DB")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".cc-switch" / "cc-switch.db"


def _base_catalog():
    return {
        "cc_switch_official_speed_tiers": False,
        "models": [],
    }


def _model_entry(slug, display=None, description=None):
    return {
        "additional_speed_tiers": [],
        "auto_compact_token_limit": 900000,
        "availability_nux": None,
        "base_instructions": "You are Codex, a coding agent. You and the user share the same workspace and collaborate to achieve the user's goals.",
        "context_window": 1000000,
        "default_reasoning_level": "high",
        "default_reasoning_summary": "none",
        "description": description or slug,
        "display_name": display or slug,
        "effective_context_window_percent": 95,
        "experimental_supported_tools": [],
        "input_modalities": ["text", "image"],
        "max_context_window": 1000000,
        "priority": 1000,
        "service_tiers": [],
        "shell_type": "shell_command",
        "slug": slug,
        "support_verbosity": False,
        "supported_in_api": True,
        "supported_reasoning_levels": [
            {"description": "Fast responses with lighter reasoning", "effort": "low"},
            {"description": "Balances speed and reasoning depth for everyday tasks", "effort": "medium"},
            {"description": "Greater reasoning depth for complex problems", "effort": "high"},
            {"description": "Extra high reasoning depth for complex problems", "effort": "xhigh"},
            {"description": "Maximum reasoning depth for the hardest problems", "effort": "max"},
            {"description": "Ultra reasoning depth", "effort": "ultra"},
        ],
        "supports_image_detail_original": False,
        "supports_parallel_tool_calls": False,
        "supports_reasoning_summaries": True,
        "supports_search_tool": False,
        "truncation_policy": {"limit": 10000, "mode": "bytes"},
        "upgrade": None,
        "visibility": "list",
    }


def _provider_catalog(models_or_slugs):
    out = []
    for item in models_or_slugs:
        if isinstance(item, dict):
            out.append({
                "model": item["model"],
                "displayName": item.get("displayName") or item["model"],
                "contextWindow": item.get("contextWindow") or 1000000,
                "inputModalities": ["text", "image"],
                "reasoningLevels": REASONING_LEVELS,
            })
        else:
            out.append({"model": item, "displayName": item, "reasoningLevels": REASONING_LEVELS})
    return {"models": out}


def _atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".agent-bridge.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def _legacy_sync_db(slugs, unified):
    """Legacy behavior retained ONLY for explicit Codex model-catalog sync."""
    db = cc_switch_db_path()
    if not db.is_file():
        return {"db": "未找到 cc-switch 数据库，仅更新模型目录文件"}
    try:
        con = sqlite3.connect(str(db), timeout=5)
    except Exception as exc:
        return {"db": "数据库暂不可写：%s" % exc}
    try:
        row = con.execute("SELECT id, settings_config FROM providers WHERE app_type='codex' AND is_current=1 LIMIT 1").fetchone()
        if not row:
            row = con.execute("SELECT id, settings_config FROM providers WHERE app_type='codex' LIMIT 1").fetchone()
        if not row:
            return {"db": "未找到 Codex 供应商配置"}
        provider_id, raw = row
        try:
            cfg = json.loads(raw) if raw else {}
        except (ValueError, TypeError):
            cfg = {}
        cfg["modelCatalog"] = _provider_catalog(slugs)
        text = cfg.get("config")
        if isinstance(text, str):
            if re.search(r'^model\s*=\s*".*"', text, re.M):
                text = re.sub(r'^model\s*=\s*".*"', 'model = "%s"' % unified, text, count=1, flags=re.M)
            else:
                text = 'model = "%s"\n' % unified + text
            if "model_provider" not in text:
                text += '\nmodel_provider = "custom"\n'
            cfg["config"] = text
        con.execute("UPDATE providers SET settings_config=? WHERE id=? AND app_type='codex'",
                    (json.dumps(cfg, ensure_ascii=False), provider_id))
        con.commit()
        return {"db": "已同步 cc-switch 当前 Codex 模型目录", "providerId": provider_id}
    except Exception as exc:
        con.rollback()
        return {"db": "数据库同步失败：%s" % exc}
    finally:
        con.close()


def import_to_cc_switch(manager, include_exposed=True):
    """Write the unified model + exposed models into cc-switch's Codex catalog.

    NEVER overwrites the active provider: creates/updates a dedicated provider entry.
    """
    return import_provider_to_cc_switch(manager, apps=["codex"], include_exposed=include_exposed)


def _gateway_urls(server):
    gateway = server.public_state().get("gateway") if hasattr(server, "public_state") else {}
    gateway = gateway or {}
    base = str(gateway.get("baseUrl") or "").strip().rstrip("/")
    root = str(gateway.get("rootUrl") or "").strip().rstrip("/")
    key = str(gateway.get("apiKey") or "").strip()
    if not base:
        port = int(getattr(server, "port", 18792) or 18792)
        host = str(getattr(server, "host", "127.0.0.1") or "127.0.0.1")
        base = "http://%s:%d/v1" % (host, port)
        root = "http://%s:%d" % (host, port)
    return root, base, key


def _selected_models(manager, server):
    """Pick models to put into cc-switch: explicit slugs if valid, else exposed models."""
    exposed = [m for m in manager.exposed_models() if m.get("enabled", True) and m.get("callable", True) is not False]
    return exposed


def _build_app_row(app, row_id, name, cfg, meta, sort_index, now_ms_val):
    return (
        row_id, app, name, json.dumps(cfg, ensure_ascii=False),
        "http://127.0.0.1:18792", "custom", now_ms_val, sort_index,
        "由聚合网关一键导入（本地网关，仅监听 127.0.0.1）",
        "openai" if app != "claude" else "anthropic",
        "#2f5fd0",
        json.dumps(meta, ensure_ascii=False),
        0, 0,
    )


def _codex_cfg(models, default_model, root_url, base_url, api_key):
    toml_model = json.dumps(default_model, ensure_ascii=False)
    toml_name = json.dumps("聚合网关", ensure_ascii=False)
    toml_base = json.dumps(base_url, ensure_ascii=False)
    text = (
        "model = " + toml_model + "\n"
        "model_provider = \"aggregate_gateway\"\n"
        "model_reasoning_effort = \"high\"\n"
        "model_context_window = 1000000\n"
        "model_auto_compact_token_limit = 900000\n\n"
        "[model_providers.aggregate_gateway]\n"
        "name = " + toml_name + "\n"
        "base_url = " + toml_base + "\n"
        "wire_api = \"responses\"\n"
        "requires_openai_auth = true\n"
    )
    catalog_models = []
    for m in models:
        slug = m["model"]
        entry = _model_entry(slug, m.get("displayName") or slug, m.get("billing") or "")
        entry["context_window"] = int(m.get("contextWindow") or 1000000)
        entry["max_context_window"] = int(m.get("contextWindow") or 1000000)
        catalog_models.append(entry)
    return {
        "auth": {"OPENAI_API_KEY": api_key},
        "config": text,
        "modelCatalog": {"cc_switch_official_speed_tiers": False, "models": catalog_models},
    }


def _claude_cfg(models, default_model, root_url, api_key):
    return {
        "env": {
            "ANTHROPIC_BASE_URL": root_url,
            "ANTHROPIC_AUTH_TOKEN": api_key,
            "ANTHROPIC_MODEL": default_model,
            "ANTHROPIC_DEFAULT_SONNET_MODEL": default_model,
            "ANTHROPIC_DEFAULT_OPUS_MODEL": default_model,
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": default_model,
        }
    }


def _opencode_cfg(models, base_url, api_key):
    entries = {}
    for m in models:
        slug = m["model"]
        ctx = int(m.get("contextWindow") or 0) or 128000
        entries[slug] = {
            "name": m.get("displayName") or slug,
            "limit": {"context": ctx, "output": min(128000, max(8192, ctx // 2))},
            "modalities": {"input": ["text", "image"], "output": ["text"]},
            "reasoning": bool(m.get("reasoning", True)),
        }
    return {
        "npm": "@ai-sdk/openai",
        "options": {"baseURL": base_url, "apiKey": api_key, "setCacheKey": True},
        "models": entries,
    }


def _dsh_cfg(models, default_model, base_url, api_key):
    entries = {}
    for m in models:
        slug = m["model"]
        ctx = int(m.get("contextWindow") or 0) or 1000000
        entries[slug] = {
            "id": slug,
            "name": m.get("displayName") or slug,
            "contextWindow": ctx,
            "maxTokens": min(128000, max(8192, ctx // 4)),
            "input": ["text", "image"],
            "reasoning": True,
            "reasoningEfforts": {"off": None, "low": "low", "medium": "medium", "high": "high"},
            "modalities": {"input": ["text", "image"], "output": ["text"]},
            "limit": {"context": ctx},
        }
    return {
        "displayName": "聚合网关",
        "name": "聚合网关",
        "apiKeyEnv": "AGGREGATE_GATEWAY_API_KEY",
        "api": "openai-responses",
        "baseURL": base_url,
        "models": entries,
        "options": {"baseURL": base_url, "apiKey": api_key, "headers": {}},
    }


def import_provider_to_cc_switch(manager, apps=None, include_exposed=True, server=None, slugs=None):
    """Create or update a NEW provider entry "聚合网关" in cc-switch.

    Hard guarantees:
      - never sets is_current=1 on our rows or on any other row;
      - never updates or deletes any pre-existing provider that isn't ours;
      - never touches cc-switch's live-state.json / settings.json active pointers.
    """
    if apps is None:
        apps = ["codex"]
    if not isinstance(apps, list):
        raise ProviderError("目标客户端列表格式无效。", code="bad_cc_switch_apps", status=400)
    cleaned_apps = []
    for app in apps:
        if not isinstance(app, str) or app not in SUPPORTED_APPS:
            raise ProviderError("不支持的 CC Switch 客户端类型：%s" % app, code="bad_cc_switch_app", status=400)
        if app not in cleaned_apps:
            cleaned_apps.append(app)
    if not cleaned_apps:
        raise ProviderError("请至少选择一个要导入的客户端（如 Codex、Claude Code、OpenCode）。", code="empty_cc_switch_apps", status=400)

    db = cc_switch_db_path()
    if not db.is_file():
        raise ProviderError("未找到 CC Switch 数据库（%s）。请先打开一次 CC Switch 再导入。" % db,
                            code="cc_switch_not_installed", status=404)

    exposed = _selected_models(manager, server)
    catalog_by_id = {m["publicId"]: m for m in exposed}
    chosen = []
    if isinstance(slugs, list) and slugs:
        for s in slugs:
            if isinstance(s, str) and s in catalog_by_id and s not in [c["publicId"] for c in chosen]:
                chosen.append(catalog_by_id[s])
    else:
        chosen = exposed
    if not chosen:
        raise ProviderError("当前没有「已启用且对外可见」的模型。请先在「模型可见性」里勾选要导入的模型。",
                            code="no_exposed_models", status=400)

    unified = manager.unified_model_name()
    items = [{
        "model": unified,
        "displayName": "统一模型 · " + unified,
        "billing": "按模型顺序跨 Agent 自动路由",
        "contextWindow": 1000000,
        "reasoning": True,
    }, {
        "model": "free",
        "displayName": "免费模型自动路由 (free)",
        "billing": "自动选择免费模型",
        "contextWindow": 1000000,
        "reasoning": True,
    }]
    seen_slugs = {unified, "free"}
    for m in chosen:
        slug = m["publicId"]
        if slug in seen_slugs:
            continue
        seen_slugs.add(slug)
        items.append({
            "model": slug,
            "displayName": m.get("name") or m["id"],
            "billing": m.get("billing") or "",
            "contextWindow": int(m.get("context") or 0) or 1000000,
            "reasoning": bool(m.get("reasoning", True)),
        })

    default_model = unified
    if server is not None and hasattr(server, "public_state"):
        root_url, base_url, api_key = _gateway_urls(server)
    else:
        port = int(getattr(server, "port", 18792) or 18792)
        host = str(getattr(server, "host", "127.0.0.1") or "127.0.0.1")
        root_url, base_url = "http://%s:%d" % (host, port), "http://%s:%d/v1" % (host, port)
        api_key = str(manager.store.local_api_key() or "")

    # Back up database before writing (online-safe backup API).
    backup_dir = db.parent / "backups"
    backup_path = None
    con = sqlite3.connect(str(db), timeout=10)
    try:
        con.execute("PRAGMA busy_timeout=10000")
        try:
            backup_dir.mkdir(parents=True, exist_ok=True)
            backup_path = backup_dir / ("cc-switch.db.before-aggregate-gateway-%s.bak" % time.strftime("%Y%m%d-%H%M%S"))
            dst = sqlite3.connect(str(backup_path))
            try:
                con.backup(dst)
            finally:
                dst.close()
        except Exception:
            backup_path = None

        now_ms_val = int(time.time() * 1000)
        created, updated, labels = 0, 0, []

        for app in cleaned_apps:
            row_id = PROVIDER_ID if app in ("opencode", "dsh") else "aggregate-gateway-" + app
            app_max_sort = con.execute(
                "SELECT COALESCE(MAX(sort_index), 0) FROM providers WHERE app_type=?", (app,)
            ).fetchone()[0] or 0
            # Keep the existing id if one of ours (by id) exists for this app, so we never duplicate or clash.
            existing = con.execute(
                "SELECT id, sort_index FROM providers WHERE id=? AND app_type=?", (row_id, app)
            ).fetchone()
            sort_index = int(existing[1]) if existing and existing[1] is not None else app_max_sort + 1

            if app == "codex":
                cfg = _codex_cfg(items, default_model, root_url, base_url, api_key)
                meta = {"commonConfigEnabled": False, "endpointAutoSelect": False, "apiFormat": "openai_responses"}
            elif app == "claude":
                cfg = _claude_cfg(items, default_model, root_url, api_key)
                meta = {"commonConfigEnabled": False, "endpointAutoSelect": False, "apiFormat": "anthropic"}
            elif app == "opencode":
                cfg = _opencode_cfg(items, base_url, api_key)
                meta = {"endpointAutoSelect": False, "liveConfigManaged": False}
            else:
                cfg = _dsh_cfg(items, default_model, base_url, api_key)
                meta = {"liveConfigManaged": False}

            row = _build_app_row(app, row_id, "聚合网关", cfg, meta, sort_index, now_ms_val)
            con.execute(
                "INSERT INTO providers (id, app_type, name, settings_config, website_url, category, created_at, "
                "sort_index, notes, icon, icon_color, meta, is_current, in_failover_queue) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(id, app_type) DO UPDATE SET "
                "name=excluded.name, settings_config=excluded.settings_config, website_url=excluded.website_url, "
                "notes=excluded.notes, icon=excluded.icon, icon_color=excluded.icon_color, meta=excluded.meta",
                row,
            )
            # Explicitly enforce our own row is never marked current.
            con.execute("UPDATE providers SET is_current=0 WHERE id=? AND app_type=?", (row_id, app))

            if app in ("codex", "opencode"):
                con.execute("DELETE FROM provider_endpoints WHERE provider_id=? AND app_type=?", (row_id, app))
                cols = [r[1] for r in con.execute("PRAGMA table_info(provider_endpoints)").fetchall()]
                keys = [k for k in ("provider_id", "app_type", "url", "added_at") if k in cols]
                vals = {"provider_id": row_id, "app_type": app, "url": base_url, "added_at": now_ms_val}
                con.execute(
                    "INSERT INTO provider_endpoints (%s) VALUES (%s)" % (",".join(keys), ",".join("?" for _ in keys)),
                    tuple(vals[k] for k in keys),
                )

            labels.append({"app": app, "id": row_id, "name": "聚合网关"})
            if existing:
                updated += 1
            else:
                created += 1

        con.commit()
    except Exception as exc:
        con.rollback()
        raise ProviderError("写入 CC Switch 数据库失败：%s" % exc, code="cc_switch_write_failed", status=500) from None
    finally:
        con.close()

    # Also sync standalone Codex catalog file if codex selected, without touching active provider config.
    if "codex" in cleaned_apps:
        catalog_path = codex_catalog_path()
        try:
            catalog = _base_catalog()
            catalog["models"] = [it["model"] for it in items]
            catalog_data = {
                "cc_switch_official_speed_tiers": False,
                "models": [_model_entry(it["model"], it["displayName"], it["billing"]) for it in items],
            }
            _atomic_write(catalog_path, (json.dumps(catalog_data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        except OSError:
            pass

    return {
        "ok": True,
        "created": created,
        "updated": updated,
        "apps": cleaned_apps,
        "providers": labels,
        "models": len(items),
        "unified": unified,
        "baseUrl": base_url,
        "activeUnchanged": True,
        "dbPath": str(db),
        "backupPath": str(backup_path) if backup_path else None,
        "updatedAt": int(time.time()),
    }
