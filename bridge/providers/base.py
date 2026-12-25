"""提供商基类与统一数据结构。"""
from __future__ import annotations

import json
import math
import re
import threading
import time
import uuid
from datetime import datetime, timezone

from ..util import ProviderError, new_id


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def quota_available(remaining):
    """Unknown quota is not exhaustion; NaN/Infinity from upstream JSON must not break routing."""
    if remaining is None or remaining == "":
        return True
    try:
        amount = float(remaining)
    except (TypeError, ValueError):
        return False
    return not math.isfinite(amount) or amount > 0


def is_free_model(item):
    if not isinstance(item, dict):
        return False
    if item.get("free") is True or item.get("tier") == "free":
        return True
    for key in ("multiplier", "providerMultiplier"):
        value = item.get(key)
        if value is not None and not isinstance(value, bool):
            try:
                if float(value) == 0:
                    return True
            except (TypeError, ValueError):
                pass
    if item.get("free") is False:
        return False
    return bool(re.match(r"^(免费|不计费|free)(?:$|[\s·/（(])", str(item.get("billing") or "").strip(), re.I))


def normalize_model(item, provider_key):
    if isinstance(item, str):
        item = {"id": item}
    item = dict(item or {})
    model_id = str(item.get("id") or "").strip()
    return {
        "id": model_id,
        "name": str(item.get("name") or model_id),
        "provider": provider_key,
        "context": item.get("context"),
        "maxOutput": item.get("maxOutput"),
        "multiplier": item.get("multiplier"),
        "billing": item.get("billing") or "",
        "tools": bool(item.get("tools", True)),
        "images": bool(item.get("images", False)),
        "reasoning": bool(item.get("reasoning", False)),
        "enabled": bool(item.get("enabled", True)),
        "note": item.get("note") or "",
        "description": str(item.get("description") or item.get("desc") or item.get("intro") or "").strip(),
        "vendor": str(item.get("vendor") or "").strip(),
        "logoUrl": str(item.get("logoUrl") or "").strip(),
        "maxAllowedSize": item.get("maxAllowedSize"),
        "tier": item.get("tier") or "",
        "free": item["free"] if isinstance(item.get("free"), bool) else None,
        "callable": item.get("callable", True) is not False,
    }


def parse_model_ids(value):
    """把逗号/换行分隔的模型 ID 文本解析成去重列表。"""
    if isinstance(value, (list, tuple)):
        parts = [str(x) for x in value]
    else:
        parts = str(value or "").replace("，", ",").splitlines()
    out, seen = [], set()
    for chunk in parts:
        for raw in chunk.split(","):
            model_id = raw.strip()
            if model_id and len(model_id) <= 200 and model_id not in seen:
                seen.add(model_id)
                out.append(model_id)
    return out


class Provider:
    """所有产品适配器的公共接口。"""

    key = ""
    family = ""
    name = ""
    region = ""          # CN / INTL / GLOBAL
    region_label = ""
    glyph = ""
    tagline = ""
    experimental = False
    supports_tools = True
    order = 50
    builtin = True
    integration = 'native'

    def __init__(self, store, settings):
        self.store = store
        self.settings = settings
        self.session = None       # 仅内存保存凭据与上游参数
        self._route_health_lock = threading.Lock()
        self.state = self._empty_state()

    # ---------------- 配置读写 ----------------
    def config(self):
        providers = self.settings.setdefault("providers", {})
        cfg = providers.setdefault(self.key, {})
        if not isinstance(cfg, dict):
            cfg = {}
            providers[self.key] = cfg
        return cfg

    def save_config(self):
        self.store.save_settings(self.settings)

    def disabled_models(self):
        value = self.config().get("disabledModels")
        return set(value) if isinstance(value, list) else set()

    def _empty_state(self):
        from .branding import product_branding
        return {
            **product_branding(self),
            "key": self.key,
            "family": self.family,
            "name": self.name,
            "region": self.region,
            "regionLabel": self.region_label,
            "glyph": self.glyph,
            "tagline": self.tagline,
            "experimental": self.experimental,
            "supportsTools": self.supports_tools,
            "builtin": self.builtin,
            "status": "disconnected",
            "source": None,
            "account": None,
            "plan": None,
            "models": [],
            "meta": {},
            "error": "",
            "updatedAt": None,
        }

    def describe(self):
        return self.state

    def set_state(self, **fields):
        self.state.update(fields)
        self.state["updatedAt"] = now_iso()
        return self.state

    def fail(self, message, code="provider_error"):
        self.session = None
        return self.set_state(status="error", error=str(message), account=None, plan=None, models=[])

    def reset(self):
        self.session = None
        self.state = self._empty_state()
        return self.state

    # ---------------- 模型开关 ----------------
    def apply_model_flags(self, models):
        disabled = self.disabled_models()
        out = []
        seen = set()
        for model in models:
            item = normalize_model(model, self.key)
            if not item["id"] or item["id"] in seen:
                continue
            seen.add(item["id"])
            item["enabled"] = item["id"] not in disabled and item.get("callable", True) is not False
            out.append(item)
        return out

    # ---------------- 需要子类实现 ----------------
    def scan(self):
        """只读探测：返回 {found, appPath, authFile, detail, region}。"""
        return {"found": False, "detail": "未实现扫描"}

    def connect(self, mode="auto", manual=None):
        raise NotImplementedError

    def refresh(self):
        raise NotImplementedError

    def stream_chat(self, payload, model):
        """产出 OpenAI 格式的 chunk dict（可能含 reasoning_content / tool_calls / usage）。"""
        raise NotImplementedError

    # ---------------- 通用聚合：把流式块拼成非流式响应 ----------------
    def chat(self, payload, model):
        started = time.time()
        completion_id = new_id("chatcmpl-")
        created = int(started)
        content, reasoning = [], []
        tool_calls = {}
        finish_reason = None
        usage = None
        model_name = model
        for chunk in self.stream_chat(payload, model):
            if not isinstance(chunk, dict):
                continue
            if chunk.get("model"):
                model_name = chunk["model"]
            if chunk.get("usage"):
                usage = chunk["usage"]
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                if delta.get("content"):
                    content.append(delta["content"])
                if delta.get("reasoning_content"):
                    reasoning.append(delta["reasoning_content"])
                for call in delta.get("tool_calls") or []:
                    index = call.get("index", 0)
                    state = tool_calls.setdefault(index, {
                        "id": call.get("id") or new_id("call_"),
                        "type": "function",
                        "function": {"name": "", "arguments": ""},
                    })
                    if call.get("id"):
                        state["id"] = call["id"]
                    fn = call.get("function") or {}
                    state["function"]["name"] += fn.get("name") or ""
                    state["function"]["arguments"] += fn.get("arguments") or ""
                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]
        message = {"role": "assistant", "content": "".join(content) if content else ("" if tool_calls else "")}
        if reasoning:
            message["reasoning_content"] = "".join(reasoning)
        if tool_calls:
            message["tool_calls"] = [tool_calls[i] for i in sorted(tool_calls)]
            if not message["content"]:
                message["content"] = None
        result = {
            "id": completion_id,
            "object": "chat.completion",
            "created": created,
            "model": model_name,
            "choices": [{"index": 0, "message": message, "finish_reason": finish_reason or ("tool_calls" if tool_calls else "stop")}],
            "usage": usage or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        }
        return result


def sse_chunk(completion_id, model, created, delta=None, finish_reason=None, usage=None, choices=None):
    chunk = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": choices if choices is not None else [{
            "index": 0,
            "delta": delta or {},
            "finish_reason": finish_reason,
        }],
    }
    if usage:
        chunk["usage"] = usage
    return chunk


def extract_text(content):
    """把 OpenAI message content（字符串或分段数组）压成纯文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict):
                if part.get("type") in ("text", "input_text", "output_text"):
                    parts.append(str(part.get("text", "")))
                elif part.get("type") in ("image_url", "input_image"):
                    parts.append("[图片]")
            elif isinstance(part, str):
                parts.append(part)
        return "\n".join(p for p in parts if p)
    if content is None:
        return ""
    return json.dumps(content, ensure_ascii=False)


def sse_encode(chunk):
    return ("data: " + json.dumps(chunk, ensure_ascii=False, separators=(",", ":")) + "\n\n").encode("utf-8")


class ProviderManager:
    """持有全部提供商实例，负责自动连接、路由解析和状态汇总。"""

    def __init__(self, store):
        self.store = store
        self.settings = store.load_settings()
        self.providers = {}
        self._route_health_lock = threading.Lock()
        self._register_builtin()

    def _register_builtin(self):
        if getattr(self.store, "demo", False):
            from .demo import DemoProvider
            self.providers[DemoProvider.key] = DemoProvider(self.store, self.settings)
            self.settings.setdefault("routing", {})
            self.route_events = self.store.load_routing_events()
            return
        from .workbuddy import WorkBuddyCN, WorkBuddyIntl
        from .trae import TraeCN, TraeIntl
        from .deepseek import DeepSeekHarness
        from .qoder import QoderCN, QoderIntl
        from .opencode import OpenCodeProvider
        from .anthropic import AnthropicProvider
        from .openai_compat import (GeminiProvider, KimiProvider, LMStudioProvider, OllamaProvider,
                                    OpenAIProvider, QwenProvider, ZhipuProvider)
        from .custom import load_custom_providers
        from .catalog import create_catalog_providers, load_registered_agents
        from .dynamic import load_dynamic_providers
        builtins = [
            WorkBuddyCN, WorkBuddyIntl, TraeCN, TraeIntl, QoderCN, QoderIntl, OpenCodeProvider,
            OpenAIProvider, AnthropicProvider, GeminiProvider, QwenProvider, KimiProvider, ZhipuProvider,
            DeepSeekHarness, OllamaProvider, LMStudioProvider,
        ]
        for cls in builtins:
            self.providers[cls.key] = cls(self.store, self.settings)
        for provider in create_catalog_providers(self.store, self.settings):
            self.providers[provider.key] = provider
        self.settings.setdefault("registeredAgents", {})
        for provider in load_registered_agents(self.store, self.settings):
            self.providers[provider.key] = provider
        for provider in load_custom_providers(self.store, self.settings):
            self.providers[provider.key] = provider
        self.settings.setdefault("dynamicProviders", {})
        for provider in load_dynamic_providers(self.store, self.settings):
            self.providers[provider.key] = provider
        self.settings.setdefault("customProviders", {})
        self.settings.setdefault("routing", {})
        self.route_events = self.store.load_routing_events()

    def add(self, provider):
        self.providers[provider.key] = provider
        return provider

    def remove(self, key):
        provider = self.providers.get(key)
        if provider is None:
            return None
        if provider.builtin:
            return None
        self.providers.pop(key, None)
        changed = False
        for bag in ("registeredAgents", "customProviders", "dynamicProviders", "providers"):
            if key in (self.settings.get(bag) or {}):
                self.settings.get(bag, {}).pop(key, None)
                changed = True
        # Clean references so deleted models never linger in the unified chain or exposure whitelist.
        prefix = key + "/"
        chain = self.route_chain()
        kept_chain = [ref for ref in chain if ref != key and not ref.startswith(prefix)]
        if kept_chain != chain:
            self.settings["routeChain"] = {"models": kept_chain}
            changed = True
        expo = self.exposure()
        kept_models = [ref for ref in expo["models"] if ref != key and not ref.startswith(prefix)]
        if kept_models != expo["models"]:
            self.settings["exposure"]["models"] = kept_models
            changed = True
        if self.settings.get("defaultModel") == key or str(self.settings.get("defaultModel") or "").startswith(prefix):
            self.settings["defaultModel"] = ""
            changed = True
        if changed:
            self.store.save_settings(self.settings)
        self.store.clear_secrets(key)
        return provider

    def get(self, key):
        return self.providers.get(key)

    def ordered(self):
        return sorted(self.providers.values(), key=lambda p: (p.order, p.name))

    def auto_connect_all(self, log=None):
        """启动时尝试读取全部内置产品的本机登录信息。"""
        results = {}
        for provider in self.ordered():
            try:
                cfg = provider.config()
                if cfg.get("enabled") is False:
                    continue
                state = provider.connect("auto")
                results[provider.key] = state.get("status")
                if log:
                    log("auto-connect %s -> %s %s" % (provider.key, state.get("status"), state.get("error") or ""))
            except Exception as exc:  # 单个产品失败不影响其他产品
                results[provider.key] = "error"
                if log:
                    log("auto-connect %s failed: %s" % (provider.key, exc))
        return results

    # ---------------- 模型聚合与路由 ----------------
    # ---------------- 对外暴露 ----------------
    def exposure(self):
        """{"mode": "all" | "selected", "models": [publicId, ...]}"""
        value = self.settings.get("exposure")
        if not isinstance(value, dict):
            value = {}
            self.settings["exposure"] = value
        mode = "selected" if value.get("mode") == "selected" else "all"
        models = [x for x in (value.get("models") or []) if isinstance(x, str)]
        return {"mode": mode, "models": models}

    def set_exposure(self, updates):
        current = self.exposure()
        if "mode" in updates and str(updates["mode"]) in ("all", "selected"):
            current["mode"] = str(updates["mode"])
        if isinstance(updates.get("models"), list):
            current["models"] = [x for x in updates["models"] if isinstance(x, str)]
        for key in ("expose", "hide"):
            if isinstance(updates.get(key), list):
                wanted = {x for x in updates[key] if isinstance(x, str)}
                if key == "expose":
                    merged = list(dict.fromkeys(list(current["models"]) + sorted(wanted)))
                else:
                    merged = [x for x in current["models"] if x not in wanted]
                current["models"] = merged
        self.settings["exposure"] = current
        self.store.save_settings(self.settings)
        return current

    @staticmethod
    def _is_exposed(item, policy):
        """Exposure only; availability (enabled/callable) is checked separately."""
        if policy.get("mode") == "all":
            return True
        return item.get("publicId") in set(policy.get("models") or [])

    def public_models(self, include_disabled=False):
        policy = self.exposure()
        out = []
        for provider in self.ordered():
            state = provider.state
            if state.get("status") != "connected":
                continue
            for model in state.get("models", []):
                if not include_disabled and not model.get("enabled", True):
                    continue
                item = dict(model)
                item["provider"] = provider.key
                item["providerName"] = provider.name
                item["providerRegion"] = provider.region
                item["publicId"] = "%s/%s" % (provider.key, model["id"])
                item["providerMultiplier"] = model.get("multiplier")
                item["free"] = is_free_model(model)
                item["exposed"] = self._is_exposed(item, policy)
                item["remaining"] = (provider.state.get("plan") or {}).get("remaining")
                out.append(item)
        return out

    def exposed_models(self, include_disabled=False):
        """Models that show up in /v1/models and can be routed to."""
        return [m for m in self.public_models(include_disabled)
                if m.get("exposed") and (include_disabled or m.get("enabled", True))]

    def free_route_refs(self):
        return {m["publicId"] for m in self.exposed_models() if m.get("free")}

    def free_models(self):
        return [m for m in self.exposed_models() if m.get("free")]

    def route_candidates(self, requested="", require_tools=False, require_vision=False):
        """Explicit request first; automatic fallback prefers free, then cheap models."""
        every = self.public_models(include_disabled=True)
        models = [m for m in every if m.get("exposed")]
        resolved = None
        if requested:
            route_names = {m["id"].lower() for m in every}
            if "/" in requested:
                provider_key = requested.split("/", 1)[0]
                if provider_key not in self.providers:
                    raise ProviderError("Model not found: %s" % requested, code="model_not_found", status=404)
            elif requested.lower() not in route_names:
                raise ProviderError("Model not found: %s" % requested, code="model_not_found", status=404)
            try:
                resolved = self.resolve(requested)
            except ProviderError as exc:
                if exc.code in ("model_disabled", "model_unavailable", "ambiguous_model"):
                    raise
                resolved = None
        first_ref = ""
        if resolved:
            provider, model_id = resolved
            model_state = next((m for m in provider.state.get("models", []) if m.get("id") == model_id), {})
            if model_state.get("enabled", True) is False:
                raise ProviderError("Model is disabled.", code="model_disabled", status=403)
            if model_state.get("callable", True) is False:
                raise ProviderError("Model is unavailable.", code="model_unavailable", status=400)
            policy = self.exposure()
            if policy.get("mode") == "selected" and (
                    "%s/%s" % (provider.key, model_id)) not in set(policy.get("models") or []):
                raise ProviderError("Model is not exposed to the public API.",
                                    code="model_not_exposed", status=403)
            first_ref = "%s/%s" % (resolved[0].key, resolved[1])
        else:
            candidates = [m for m in every if m["id"].lower() == requested.lower()]
            if len(candidates) == 1:
                first_ref = candidates[0]["publicId"]
        if first_ref:
            first = next((m for m in models if m["publicId"] == first_ref), None)
            if first:
                yield first, "explicit"
            elif resolved:
                yield {"publicId": first_ref}, "explicit"
        policy = self.settings.get("routing") or {}
        candidates = []
        for index, model in enumerate(models):
            if model["publicId"] == first_ref:
                continue
            if require_tools and not model.get("tools", True):
                continue
            if require_vision and not model.get("images"):
                continue
            if not model.get("enabled", True) or model.get("callable", True) is False:
                continue
            remaining = model.get("remaining")
            exhausted = remaining is not None and float(remaining) <= 0
            candidates.append((model, index, exhausted))
        if policy.get("preferFree", True):
            free = [pair for pair in candidates if pair[0].get("free")]
            paid = [pair for pair in candidates if not pair[0].get("free")]
            free.sort(key=lambda pair: (pair[2], pair[0].get("providerMultiplier") if pair[0].get("providerMultiplier") is not None else 1000000, pair[1]))
            paid.sort(key=lambda pair: (pair[2], pair[0].get("providerMultiplier") if pair[0].get("providerMultiplier") is not None else 1000000, pair[1]))
            candidates = free + paid
        for model, _, _ in candidates:
            yield model, "auto"

    def record_route(self, event):
        event = dict(event)
        event.setdefault("time", now_iso())
        self.route_events.append(event)
        del self.route_events[:-80]
        try:
            self.store.save_routing_events(self.route_events)
        except Exception:
            pass

    @staticmethod
    def _has_quota(remaining):
        return quota_available(remaining)

    def route_chain(self):
        value = self.settings.get("routeChain")
        entries = value.get("models") if isinstance(value, dict) else None
        out, seen = [], set()
        for ref in entries or []:
            if isinstance(ref, str) and ref not in seen:
                seen.add(ref)
                out.append(ref)
        return out

    def set_route_chain(self, refs):
        if not isinstance(refs, list) or len(refs) > 200:
            raise ProviderError("路由链格式无效。", code="bad_route_chain", status=400)
        cleaned = []
        for ref in refs:
            if not isinstance(ref, str) or not ref.strip() or len(ref.strip()) > 300:
                raise ProviderError("每个路由候选都需要一个模型 ID。", code="bad_route_chain", status=400)
            ref = ref.strip()
            if ref not in cleaned:
                cleaned.append(ref)
        self.settings["routeChain"] = {"models": cleaned}
        self.store.save_settings(self.settings)
        return self.unified_route_state()

    def unified_model_name(self):
        name = str((self.settings.get("routing") or {}).get("unifiedModel") or "omniroute").strip().lower()
        return re.sub(r"[^a-z0-9._-]", "", name)[:60] or "omniroute"

    def _route_health(self):
        """Failed chain entries stay disabled until the user explicitly re-queues them."""
        with self._route_health_lock:
            return {ref: dict(entry) for ref, entry in self._route_health_state().items()}

    def _route_health_state(self):
        state = getattr(self, "_route_health_state_data", None)
        if state is None:
            state = self._route_health_state_data = {}
        return state

    def note_route_failure(self, ref, empty=False):
        now = time.time()
        with self._route_health_lock:
            state = self._route_health_state()
            previous = state.get(ref) or {}
            state[ref] = {
                "coolUntil": 0,
                "failures": int(previous.get("failures") or 0) + 1,
                "empty": bool(empty),
                "disabled": True,
                "failedAt": now,
                "note": "额度已用尽，需手动重新加入队列" if empty else "最近调用失败，已暂停自动重试，需手动重新加入队列",
            }

    def requeue_route_health(self, ref):
        """Explicitly re-enable one model in the unified chain; returns True if it was disabled."""
        with self._route_health_lock:
            return self._route_health_state().pop(ref, None) is not None

    def note_route_success(self, ref):
        with self._route_health_lock:
            self._route_health_state().pop(ref, None)

    def reset_route_health(self):
        with self._route_health_lock:
            self._route_health_state().clear()

    def unified_route_entries(self):
        """Resolve the user's chain against the live catalog without silently adding models."""
        catalog = self.public_models(include_disabled=True)
        index = {item["publicId"]: item for item in catalog}
        health = self._route_health()
        entries = []
        for ref in self.route_chain():
            item = index.get(ref)
            reason = ""
            if item is None:
                reason = "模型已移除或未连接"
            elif item.get("callable", True) is False:
                reason = "上游标记为不可调用"
            elif not item.get("enabled", True):
                reason = "模型已在目录中停用"
            elif not quota_available(item.get("remaining")):
                reason = "服务商报告的额度已用尽"
            elif ref in health:
                reason = health[ref].get("note") or "最近调用失败，暂时冷却"
            entries.append({"publicId": ref, "model": item, "ready": not reason, "reason": reason,
                            "disabled": bool(health.get(ref, {}).get("disabled")),
                            "coolUntil": health.get(ref, {}).get("coolUntil")})
        return entries

    def unified_route_state(self):
        entries = self.unified_route_entries()
        policy = self.settings.get("routing") or {}
        now = time.time()
        return {
            "name": self.unified_model_name(),
            "models": [ref for ref in self.route_chain()],
            "ready": sum(1 for entry in entries if entry["ready"]),
            "status": [
                {"publicId": entry["publicId"], "ready": entry["ready"], "reason": entry["reason"],
                 "disabled": bool(entry.get("disabled")),
                 "cooling": bool(entry.get("coolUntil") and entry["coolUntil"] > now),
                 "providerName": (entry["model"] or {}).get("providerName") or "",
                 "modelName": (entry["model"] or {}).get("name") or ""}
                for entry in entries
            ],
            "policy": {"allowPaidFallback": bool(policy.get("allowPaidFallback", True)),
                       "freeRouting": bool(policy.get("freeRouting", True))},
        }

    def routing_state(self):
        policy = self.settings.get("routing") or {}
        models = self.exposed_models()
        free = [m for m in models if m.get("free")]
        return {"policy": policy, "freeModels": len(free), "candidates": len(models),
                "exposure": self.exposure(),
                "unified": self.unified_route_state(),
                "events": list(self.route_events)[-20:][::-1],
                "active": bool(policy.get("enabled", True))}

    def resolve(self, model_ref):
        """Resolve a public model reference."""
        ref = str(model_ref or "").strip()
        if not ref:
            ref = self.settings.get("defaultModel") or ""
        aliases = self.settings.get("aliases") or {}
        if ref in aliases:
            ref = aliases[ref]
        if "/" in ref:
            prefix, rest = ref.split("/", 1)
            provider = self.providers.get(prefix)
            if provider and provider.state.get("status") == "connected":
                for model in provider.state.get("models", []):
                    if model.get("id") == rest:
                        if model.get("callable", True) is False:
                            raise ProviderError("Model is unavailable.", code="model_unavailable", status=400)
                        if not model.get("enabled", True):
                            raise ProviderError("Model is disabled.", code="model_disabled", status=403)
                        return provider, rest
                if rest in provider.disabled_models():
                    raise ProviderError("Model is disabled.", code="model_disabled", status=403)
                return provider, rest
        matches, disabled_matches, unavailable_matches = [], [], []
        for provider in self.ordered():
            if provider.state.get("status") != "connected":
                continue
            for model in provider.state.get("models", []):
                if model["id"].lower() != ref.lower():
                    continue
                if model.get("callable", True) is False:
                    unavailable_matches.append((provider, model["id"]))
                elif not model.get("enabled", True):
                    disabled_matches.append((provider, model["id"]))
                else:
                    matches.append((provider, model["id"]))
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            names = ", ".join("%s/%s" % (p.key, m) for p, m in matches)
            raise ProviderError("Ambiguous model: %s" % names, code="ambiguous_model", status=400)
        if unavailable_matches:
            raise ProviderError("Model is unavailable.", code="model_unavailable", status=400)
        if disabled_matches:
            raise ProviderError("Model is disabled.", code="model_disabled", status=403)
        raise ProviderError("Model not found: %s" % ref, code="model_not_found", status=404)

    def summary(self):
        models = self.public_models()
        connected = [p for p in self.providers.values() if p.state.get("status") == "connected"]
        return {"providerCount": len(self.providers), "connectedCount": len(connected), "modelCount": len(models), "models": models}

    def regenerate_routing(self):
        """Refresh connected providers' model catalogs and multiplier data."""
        refreshed, errors = [], {}
        for provider in self.ordered():
            if provider.state.get("status") != "connected":
                continue
            try:
                provider.refresh()
                refreshed.append(provider.key)
            except Exception as exc:
                errors[provider.key] = str(exc)[:160]
        self.store.save_settings(self.settings)
        return {"refreshed": refreshed, "errors": errors, "routing": self.routing_state()}

    def set_routing_policy(self, updates):
        routing = self.settings.setdefault("routing", {})
        if "unifiedModel" in updates:
            raw = str(updates.get("unifiedModel") or "").strip().lower()
            clean = re.sub(r"[^a-z0-9._-]", "-", raw)
            clean = re.sub(r"-+", "-", clean).strip("-._")[:60]
            if not clean:
                raise ProviderError("统一模型名称只能包含字母、数字、点、下划线或短横线（1-60 字符）。",
                                    code="bad_unified_name", status=400)
            if clean in ("auto", "free"):
                raise ProviderError("auto 和 free 是内置路由名称，请换一个统一模型名称。",
                                    code="reserved_model_name", status=400)
            existing = {m.get("publicId") for m in self.public_models(include_disabled=True)}
            if clean in existing:
                raise ProviderError("该名称与已有模型 ID 冲突，请换一个名称。",
                                    code="reserved_model_name", status=400)
            routing["unifiedModel"] = clean
        for key in ("enabled", "preferFree", "allowPaidFallback", "maxAttempts", "freeRouting"):
            if key in updates:
                routing[key] = updates[key]
        if updates.get("freeRouting") is False:
            routing["preferFree"] = False
        if updates.get("freeRouting") is True:
            routing["preferFree"] = True
        self.store.save_settings(self.settings)
        return self.routing_state()

    def recommendations(self, limit=3):
        paid = [m for m in self.exposed_models() if not m.get("free")]
        paid.sort(key=lambda m: (m.get("providerMultiplier") if m.get("providerMultiplier") is not None else 1e9))
        return [{"publicId": m["publicId"], "name": m.get("name") or m["id"], "multiplier": m.get("providerMultiplier"), "billing": m.get("billing", "")} for m in paid[:limit]]
