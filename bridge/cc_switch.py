"""Sync the unified/exposed model catalog with cc-switch (local only).

cc-switch stores its Codex model catalog in ~/.codex/cc-switch-model-catalog.json
and the active provider's settings_config.modelCatalog in ~/.cc-switch/cc-switch.db.
This module keeps both in sync without touching cc-switch's credentials or auth.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
from pathlib import Path

from .util import ProviderError

REASONING_LEVELS = ["low", "medium", "high", "xhigh", "max", "ultra"]


def codex_catalog_path():
    root = os.environ.get("CODEX_HOME")
    return (Path(root).expanduser().resolve() if root else Path.home() / ".codex") / "cc-switch-model-catalog.json"


def cc_switch_db_path():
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


def _provider_catalog(slugs):
    return {"models": [{"model": slug, "displayName": slug, "reasoningLevels": REASONING_LEVELS} for slug in slugs]}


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


def _sync_db(slugs, unified):
    db = cc_switch_db_path()
    if not db.is_file():
        return {"db": "未找到 cc-switch 数据库，仅更新模型目录文件"}
    try:
        con = sqlite3.connect(str(db), timeout=3)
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
            import re
            if re.search(r'^model\s*=\s*".*"', text, re.M):
                text = re.sub(r'^model\s*=\s*".*"', 'model = "%s"' % unified, text, count=1, flags=re.M)
            else:
                text = 'model = "%s"\n' % unified + text
            if "model_provider" not in text:
                text += '\nmodel_provider = "custom"\n'
            cfg["config"] = text
        con.execute("UPDATE providers SET settings_config=? WHERE id=?", (json.dumps(cfg, ensure_ascii=False), provider_id))
        con.commit()
        return {"db": "已同步 cc-switch 当前供应商", "providerId": provider_id}
    except Exception as exc:
        con.rollback()
        return {"db": "数据库同步失败：%s" % exc}
    finally:
        con.close()


def import_to_cc_switch(manager, include_exposed=True):
    """Write the unified model + exposed models into cc-switch's Codex catalog."""
    unified = manager.unified_model_name()
    slugs = [unified, "auto", "free"]
    catalog = _base_catalog()
    catalog["models"].append(_model_entry(unified, "统一模型 · " + unified, "按自定义顺序跨 Agent 路由"))
    catalog["models"].append(_model_entry("auto", "自动路由（免费优先）", "免费优先，失败自动切换"))
    catalog["models"].append(_model_entry("free", "免费模型自动路由", "自动选择免费模型"))
    if include_exposed:
        for model in manager.exposed_models():
            slug = model["publicId"]
            if slug in slugs:
                continue
            slugs.append(slug)
            catalog["models"].append(_model_entry(slug, model.get("name") or model["id"], model.get("billing") or ""))
    path = codex_catalog_path()
    backup = None
    if path.is_file():
        backup = path.with_name(path.name + ".agent-bridge.bak")
        try:
            shutil.copy2(path, backup)
        except OSError:
            backup = None
    _atomic_write(path, (json.dumps(catalog, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    db_info = _sync_db(slugs, unified)
    return {
        "ok": True,
        "catalogPath": str(path),
        "backupPath": str(backup) if backup else None,
        "models": len(catalog["models"]),
        "unified": unified,
        "db": db_info.get("db"),
        "updatedAt": int(time.time()),
    }
