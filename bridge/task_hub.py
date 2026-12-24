"""Local multi-provider task orchestration for connected model accounts.

Task prompts and results are kept in process memory only. This module never
persists provider credentials, task inputs, or generated outputs to disk.
"""
from __future__ import annotations

import copy
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from .providers.base import extract_text, is_free_model, quota_available
from .util import ProviderError, mask_text

MAX_PROMPT_CHARS = 20000
MAX_CONTEXT_CHARS = 48000
MAX_HISTORY = 20
MAX_STEPS = 4
MAX_ACTIVE = 2
MAX_OUTPUT_TOKENS = 2048

_ROLE_GUIDANCE = {
    "规划": "拆解目标、约束、假设与可执行步骤。不要提前声称任务已经完成。",
    "执行": "根据原始任务和前序方案产出可交付内容。若任务涉及代码，请给出明确的实现内容或补丁建议；你没有本地文件或命令工具，不得声称已修改文件或运行命令。",
    "复核": "复核前序内容的正确性、遗漏和风险，必要时修正，并给出一份完整的最终答复。",
}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _text_content(message):
    if not isinstance(message, dict):
        return ""
    return extract_text(message.get("content"))


class TaskHub:
    """Run explicit single-model or sequential multi-model workflows."""

    def __init__(self, manager, max_workers=MAX_ACTIVE):
        self.manager = manager
        self._lock = threading.RLock()
        self._tasks = {}
        self._order = []
        self._provider_locks = {}
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="task-hub")
        self._closed = False

    def _available_models(self):
        return {item.get("publicId"): item for item in self.manager.public_models()
                if item.get("publicId") and item.get("enabled", True) and item.get("callable", True)}

    def _provider_lock(self, key):
        with self._lock:
            if key not in self._provider_locks:
                self._provider_locks[key] = threading.Lock()
            return self._provider_locks[key]

    @staticmethod
    def _has_quota(remaining):
        return quota_available(remaining)

    def _resolve_selected(self, model_ref, available):
        if not isinstance(model_ref, str) or not model_ref or len(model_ref) > 300:
            raise ProviderError("每个执行步骤都必须选择一个已连接模型。", code="task_model_required", status=400)
        item = available.get(model_ref)
        if not item:
            raise ProviderError("模型不可用或未连接：%s。请刷新模型目录后重试。" % model_ref,
                                code="task_model_unavailable", status=400)
        provider = self.manager.get(item.get("provider"))
        model_id = item.get("id")
        if provider is None or provider.state.get("status") != "connected" or not model_id:
            raise ProviderError("模型所属账号已断开，请重新连接后重试。", code="task_provider_disconnected", status=400)
        return {"provider": provider.key, "providerName": provider.name,
                "model": model_id, "publicId": item["publicId"],
                "modelName": item.get("name") or model_id,
                "billing": item.get("billing") or "计费未知",
                "remaining": item.get("remaining"), "free": bool(item.get("free"))}

    def _free_assignments(self, count, available):
        candidates = [item for item in available.values()
                      if item.get("free") and self._has_quota(item.get("remaining"))]
        if not candidates:
            raise ProviderError("没有明确标记为免费、且额度已确认可用的已连接模型。免费额度模式不会改用付费模型。",
                                code="task_no_free_model", status=503)
        # Prefer different providers, while preserving provider/model order. Credit units
        # are provider-specific, so do not compare raw balances between services.
        assignments = []
        used_providers = set()
        remaining = list(candidates)
        for _ in range(count):
            choice_index = next((i for i, item in enumerate(remaining)
                                 if item.get("provider") not in used_providers), 0)
            item = remaining.pop(choice_index)
            assignments.append(self._resolve_selected(item["publicId"], available))
            used_providers.add(item.get("provider"))
            if not remaining:
                remaining = list(candidates)
        return assignments

    def _build_steps(self, body, available):
        workflow = str(body.get("workflow") or "single")
        policy = str(body.get("costPolicy") or "free-only")
        if workflow not in ("single", "collaborate"):
            raise ProviderError("不支持的任务流程。", code="task_bad_workflow", status=400)
        if policy not in ("free-only", "selected"):
            raise ProviderError("不支持的成本策略。", code="task_bad_policy", status=400)

        if workflow == "single":
            if policy == "free-only":
                assignment = self._free_assignments(1, available)[0]
            else:
                assignment = self._resolve_selected(body.get("model"), available)
            return workflow, policy, [{"role": "执行", **assignment}]

        steps = body.get("steps")
        if policy == "free-only":
            roles = ["规划", "执行", "复核"]
            assignments = self._free_assignments(len(roles), available)
            return workflow, policy, [{"role": role, **assignment} for role, assignment in zip(roles, assignments)]
        if not isinstance(steps, list) or not 2 <= len(steps) <= MAX_STEPS:
            raise ProviderError("协作流程需要 2 到 4 个步骤。", code="task_bad_steps", status=400)
        resolved = []
        for index, step in enumerate(steps):
            if not isinstance(step, dict):
                raise ProviderError("协作步骤格式无效。", code="task_bad_steps", status=400)
            role = str(step.get("role") or ("步骤 %d" % (index + 1))).strip()[:32]
            if not role:
                role = "步骤 %d" % (index + 1)
            resolved.append({"role": role, **self._resolve_selected(step.get("model"), available)})
        return workflow, policy, resolved

    def create(self, body):
        if not isinstance(body, dict):
            raise ProviderError("任务请求必须是对象。", code="task_bad_request", status=400)
        prompt = body.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ProviderError("请先写下要完成的任务。", code="task_prompt_required", status=400)
        prompt = prompt.strip()
        if len(prompt) > MAX_PROMPT_CHARS:
            raise ProviderError("任务内容最多 %d 个字符。" % MAX_PROMPT_CHARS,
                                code="task_prompt_too_long", status=400)
        available = self._available_models()
        workflow, policy, steps = self._build_steps(body, available)
        with self._lock:
            if self._closed:
                raise ProviderError("任务中心正在关闭，请稍后重试。", code="task_hub_closed", status=503)
            active = sum(1 for task in self._tasks.values() if task["status"] in ("queued", "running"))
            if active >= MAX_ACTIVE:
                raise ProviderError("当前最多同时执行 %d 个任务，请等一个任务完成后再提交。" % MAX_ACTIVE,
                                    code="task_capacity", status=429)
            task_id = "task_" + uuid.uuid4().hex
            now = _now()
            task = {
                "id": task_id, "status": "queued", "workflow": workflow, "costPolicy": policy,
                "prompt": prompt, "createdAt": now, "updatedAt": now, "startedAt": None,
                "finishedAt": None, "steps": [dict(step, status="queued", output="", usage={}, error="",
                                                      startedAt=None, finishedAt=None) for step in steps],
                "finalOutput": "", "error": "", "notice": "任务文本会发送给所选服务商；本机任务中心不写入磁盘。",
            }
            self._tasks[task_id] = task
            self._order.append(task_id)
            self._prune_locked()
            self._executor.submit(self._run, task_id)
            return self._summary(task)

    def _prune_locked(self):
        while len(self._order) > MAX_HISTORY:
            old_id = next((task_id for task_id in self._order
                           if self._tasks.get(task_id, {}).get("status") not in ("queued", "running")), None)
            if old_id is None:
                break
            self._order.remove(old_id)
            self._tasks.pop(old_id, None)

    @staticmethod
    def _summary(task):
        return {
            "id": task["id"], "status": task["status"], "workflow": task["workflow"],
            "costPolicy": task["costPolicy"], "promptPreview": task["prompt"][:140],
            "createdAt": task["createdAt"], "updatedAt": task["updatedAt"],
            "startedAt": task["startedAt"], "finishedAt": task["finishedAt"],
            "error": task["error"], "stepCount": len(task["steps"]),
            "steps": [{"role": step["role"], "model": step["publicId"],
                       "providerName": step["providerName"], "modelName": step["modelName"],
                       "billing": step["billing"], "status": step["status"], "error": step["error"]}
                      for step in task["steps"]],
        }

    def list_tasks(self):
        with self._lock:
            return [self._summary(self._tasks[task_id]) for task_id in reversed(self._order)
                    if task_id in self._tasks]

    def get_task(self, task_id):
        with self._lock:
            task = self._tasks.get(task_id)
            return copy.deepcopy(task) if task else None

    def _set_task(self, task_id, **fields):
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return
            task.update(fields)
            task["updatedAt"] = _now()

    def _run(self, task_id):
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return
            task["status"] = "running"
            task["startedAt"] = _now()
            task["updatedAt"] = task["startedAt"]
            prompt = task["prompt"]
            steps = task["steps"]
        prior = []
        total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        try:
            for index, step in enumerate(steps):
                self._set_step(task_id, index, status="running", startedAt=_now())
                provider = self.manager.get(step["provider"])
                if provider is None or provider.state.get("status") != "connected":
                    raise ProviderError("%s 所属账号已断开。" % step["providerName"], code="task_provider_disconnected", status=503)
                model_state = next((model for model in provider.state.get("models", [])
                                    if model.get("id") == step["model"]), None)
                if model_state is None or model_state.get("enabled", True) is False or model_state.get("callable", True) is False:
                    raise ProviderError("%s 的模型已停用或不可调用，任务已停止。" % step["publicId"],
                                        code="task_model_unavailable", status=400)
                if task["costPolicy"] == "free-only":
                    remaining_credits = (provider.state.get("plan") or {}).get("remaining")
                    if not is_free_model(model_state) or not self._has_quota(remaining_credits):
                        raise ProviderError("%s 当前不再满足免费额度条件，任务已停止且不会改用付费模型。" % step["publicId"],
                                            code="task_free_model_changed", status=503)
                if index == 0:
                    user_content = prompt
                else:
                    previous = "\n\n".join("【%s · %s】\n%s" % (item["role"], item["publicId"], item["output"])
                                            for item in prior)
                    user_content = "原始任务：\n%s\n\n前序模型输出：\n%s" % (prompt, previous)
                if len(user_content) > MAX_CONTEXT_CHARS:
                    raise ProviderError("前序模型输出过长，超过安全上下文上限；已停止后续步骤，未截断内容继续发送。",
                                        code="task_context_too_large", status=400)
                guidance = _ROLE_GUIDANCE.get(step["role"], "完成“%s”角色对应的工作，并基于原始任务与前序结果给出可核查的输出。" % step["role"])
                system = ("你是本地聚合网关任务中的一个模型步骤。\n"
                          "当前角色：%s。\n%s\n"
                          "必须区分建议与已执行操作。你没有本地文件系统、命令执行或其他模型工具；不得声称已经修改文件、运行测试或完成账号签到。"
                          % (step["role"], guidance))
                request = {
                    "model": step["model"], "stream": False, "max_tokens": MAX_OUTPUT_TOKENS,
                    "messages": [{"role": "system", "content": system},
                                 {"role": "user", "content": user_content}],
                }
                with self._provider_lock(provider.key):
                    completion = provider.chat(request, step["model"])
                choices = completion.get("choices") or []
                message = (choices[0].get("message") or {}) if choices else {}
                output = _text_content(message).strip()
                if not output:
                    raise ProviderError("%s 没有返回可显示的文本结果。" % step["providerName"],
                                        code="task_empty_output", status=502)
                usage = completion.get("usage") if isinstance(completion.get("usage"), dict) else {}
                usage = {key: int(usage.get(key) or 0) for key in total_usage}
                for key in total_usage:
                    total_usage[key] += usage[key]
                completed = dict(step, status="completed", output=output, usage=usage, error="",
                                 startedAt=step.get("startedAt") or _now(), finishedAt=_now())
                prior.append(completed)
                self._set_step(task_id, index, status="completed", output=output, usage=usage,
                               finishedAt=completed["finishedAt"])
            self._set_task(task_id, status="completed", finalOutput=prior[-1]["output"] if prior else "",
                           usage=total_usage, finishedAt=_now(), error="")
        except ProviderError as exc:
            current_index = next((index for index, step in enumerate(steps) if step.get("status") == "running"), None)
            if current_index is not None:
                self._set_step(task_id, current_index, status="error", error=exc.message, finishedAt=_now())
            for index, step in enumerate(steps):
                if step.get("status") == "queued":
                    self._set_step(task_id, index, status="skipped", error="前一步失败，未继续调用。", finishedAt=_now())
            self._set_task(task_id, status="error", error=exc.message, usage=total_usage, finishedAt=_now())
        except Exception as exc:
            message = "任务步骤失败：%s" % mask_text(exc, 180)
            current_index = next((index for index, step in enumerate(steps) if step.get("status") == "running"), None)
            if current_index is not None:
                self._set_step(task_id, current_index, status="error", error=message, finishedAt=_now())
            for index, step in enumerate(steps):
                if step.get("status") == "queued":
                    self._set_step(task_id, index, status="skipped", error="前一步失败，未继续调用。", finishedAt=_now())
            self._set_task(task_id, status="error", error=message, usage=total_usage, finishedAt=_now())

    def _set_step(self, task_id, index, **fields):
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or index < 0 or index >= len(task["steps"]):
                return
            task["steps"][index].update(fields)
            task["updatedAt"] = _now()

    def close(self):
        with self._lock:
            self._closed = True
        self._executor.shutdown(wait=False, cancel_futures=True)
