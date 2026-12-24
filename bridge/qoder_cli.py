"""Qoder CLI（qoderclicn / qodercli）调用与 stream-json 解析工具。

CLI 本身负责登录态、额度和模型访问；本模块只负责：
  - 查找本机 Qoder CLI；
  - 调用 --list-models 获取模型；
  - 以 --print --output-format stream-json 执行对话，并把累积快照还原成增量文本。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .discovery import home_dir
from .util import ProviderError, mask_text

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_EFFORT_SUFFIX = re.compile(r"^(.*)-effort-(low|medium|high|xhigh|max)$")

# 与 qodercli 1.1.41 的 --list-models 对齐；仅在 CLI 未返回列表时作为回退。
STATIC_MODELS = [
    {"id": "qoder-cn", "name": "Qoder CN Auto", "cliModel": "auto", "reasoning": True},
    {"id": "auto", "name": "Auto", "cliModel": "auto", "reasoning": True},
    {"id": "ultimate", "name": "Ultimate", "cliModel": "Ultimate", "reasoning": True},
    {"id": "performance", "name": "Performance", "cliModel": "Performance", "reasoning": True},
    {"id": "efficient", "name": "Efficient", "cliModel": "Efficient", "reasoning": True},
    {"id": "lite", "name": "Lite", "cliModel": "Lite", "reasoning": True},
    {"id": "cantus", "name": "Cantus", "cliModel": "Cantus", "reasoning": True},
    {"id": "qwen3.8-max", "name": "Qwen3.8-Max", "cliModel": "Qwen3.8-Max", "reasoning": True},
    {"id": "qwen3.8-flash", "name": "Qwen3.8-Flash", "cliModel": "Qwen3.8-Flash", "reasoning": True},
    {"id": "qwen3.7-max", "name": "Qwen3.7-Max", "cliModel": "Qwen3.7-Max", "reasoning": True},
    {"id": "qwen3.7-plus", "name": "Qwen3.7-Plus", "cliModel": "Qwen3.7-Plus", "reasoning": True},
    {"id": "kimi-k3", "name": "Kimi-K3", "cliModel": "Kimi-K3", "reasoning": True},
    {"id": "kimi-k2.7-code", "name": "Kimi-K2.7-Code", "cliModel": "Kimi-K2.7-Code", "reasoning": True},
    {"id": "glm-5.3", "name": "GLM-5.3", "cliModel": "GLM-5.3", "reasoning": True},
    {"id": "glm-5.3-flash", "name": "GLM-5.3-Flash", "cliModel": "GLM-5.3-Flash", "reasoning": True},
    {"id": "deepseek-v4-pro", "name": "DeepSeek-V4-Pro", "cliModel": "DeepSeek-V4-Pro", "reasoning": True},
    {"id": "deepseek-v4-flash", "name": "DeepSeek-V4-Flash", "cliModel": "DeepSeek-V4-Flash", "reasoning": True},
    {"id": "minimax-m3", "name": "MiniMax-M3", "cliModel": "MiniMax-M3", "reasoning": True},
]

_EFFORT_BASES = ("qwen3.8-max", "qwen3.7-max")
ATTACHMENT_INSTRUCTION = (
    "Answer the attached OpenAI-compatible chat completion request. "
    "Return only the final assistant message content."
)


def cli_names(region):
    return ("qoderclicn",) if region == "CN" else ("qodercli",)


def token_env_name(region):
    return "QODERCN_PERSONAL_ACCESS_TOKEN" if region == "CN" else "QODER_PAT"


def cli_home_candidates(region):
    home = Path(home_dir())
    return [home / ".qoderworkcn", home / ".qoder-cn"] if region == "CN" else [home / ".qoder"]


def cli_env_override(region):
    if region == "CN":
        return ("QODERCN_CLI_PATH", "QODER_CLI_PATH")
    return ("QODERCLI_PATH", "QODER_CLI_PATH")


def find_qoder_cli(region, environ=None):
    environ = os.environ if environ is None else environ
    for name in cli_env_override(region):
        value = str(environ.get(name) or "").strip().strip('"')
        if value and os.path.isfile(value):
            return os.path.abspath(value)
    for name in cli_names(region):
        found = shutil.which(name)
        if found and os.path.isfile(found):
            return os.path.abspath(found)
    appdata = environ.get("APPDATA") or ""
    local = environ.get("LOCALAPPDATA") or ""
    home = Path(environ.get("USERPROFILE") or environ.get("HOME") or home_dir())
    candidates = []
    for name in cli_names(region):
        candidates.extend([
            os.path.join(appdata, "npm", name + ".cmd") if appdata else "",
            os.path.join(appdata, "npm", name + ".exe") if appdata else "",
            os.path.join(local, "Programs", name, name + ".exe") if local else "",
            str(home / ".local" / "bin" / name),
            str(home / ".qoder" / "bin" / (name + ".exe")),
            str(home / ".qoderworkcn" / "bin" / (name + ".exe")),
            str(home / ".qoder-cn" / "bin" / (name + ".exe")),
        ])
    for path in candidates:
        if path and os.path.isfile(path):
            return os.path.abspath(path)
    return ""


def normalize_model_id(raw):
    return re.sub(r"\s+", "-", str(raw or "").strip().lower())


def parse_cli_models(stdout):
    """解析 `qoderclicn --list-models` 输出，返回 [{id,name,cliModel,reasoning}]。"""
    lines = [_ANSI.sub("", line).strip() for line in str(stdout or "").splitlines()]
    parsed, seen = [], set()
    for line in lines:
        if not line:
            continue
        if re.match(r"^MODEL(?:\s+.*)?$", line, re.I):
            continue
        if re.match(r"^[-─=]+$", line):
            continue
        if re.match(r"^(?:Warning:|Failed |Error:|Assertion failed:|Not logged in)", line, re.I):
            continue
        name, cli_model = line, line
        match = re.match(r"^(.+?)\s+\(([^()]+)\)$", line)
        if match:
            name = match.group(1).strip()
            raw_key = match.group(2).strip()
            cli_model = raw_key if raw_key and not raw_key.endswith(("…", "...")) else name
        model_id = normalize_model_id(cli_model)
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        parsed.append({"id": model_id, "name": name, "cliModel": cli_model, "reasoning": True})
    return parsed


def active_cli_models(stdout=None):
    """把 CLI 动态列表与静态回退合并，并生成推理强度别名。"""
    dynamic = parse_cli_models(stdout or "")
    if not dynamic:
        dynamic = [dict(item) for item in STATIC_MODELS]
    else:
        # 保留 qoder-cn 默认别名
        if not any(item["id"] == "qoder-cn" for item in dynamic):
            dynamic.insert(0, {"id": "qoder-cn", "name": "Qoder CN Auto", "cliModel": "auto", "reasoning": True})
    out, seen = [], set()
    for item in dynamic:
        if item["id"] not in seen:
            seen.add(item["id"])
            out.append(item)
        base_id = item["id"]
        if base_id in _EFFORT_BASES:
            for effort in ("low", "medium", "high", "max"):
                alias_id = "%s-effort-%s" % (base_id, effort)
                if alias_id not in seen:
                    seen.add(alias_id)
                    out.append({"id": alias_id, "name": "%s %s" % (item["name"], effort),
                                "cliModel": item["cliModel"], "reasoning": True, "effort": effort})
    return out


def resolve_cli_model(model_id, catalog=None):
    """把公开模型 ID 映射为 CLI 的 --model 值与可选 --reasoning-effort。"""
    ref = str(model_id or "").strip()
    match = _EFFORT_SUFFIX.match(ref)
    base_id = match.group(1) if match else ref
    effort = match.group(2) if match else ""
    catalog = catalog or {}
    entry = catalog.get(base_id) or catalog.get(ref)
    if isinstance(entry, dict):
        return str(entry.get("cliModel") or base_id), str(entry.get("effort") or effort or "")
    for item in STATIC_MODELS:
        if item["id"] == base_id or item["cliModel"].lower() == base_id.lower():
            return str(item["cliModel"]), effort
    return base_id or "auto", effort


def _command_for_cli(cli_path, args):
    path = str(cli_path)
    if os.name == "nt" and path.lower().endswith((".cmd", ".bat")):
        comspec = os.environ.get("ComSpec") or "cmd.exe"
        return [comspec, "/d", "/s", "/c", subprocess.list2cmdline([path] + list(args))]
    return [path] + list(args)


def spawn_cli(cli_path, args, env, cwd, stderr_file):
    try:
        return subprocess.Popen(
            _command_for_cli(cli_path, args), cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=stderr_file, text=True, encoding="utf-8", errors="replace",
            bufsize=1, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        raise ProviderError("无法启动 Qoder CLI：%s" % mask_text(exc, 160), code="cli_spawn_failed", status=502) from None


def run_cli_simple(cli_path, args, env, cwd, timeout=15):
    """运行短命令（--list-models），返回 (returncode, stdout, stderr)。"""
    with tempfile.TemporaryFile(mode="w+b") as err_file:
        proc = spawn_cli(cli_path, args, env, cwd, err_file)
        try:
            stdout, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                stdout, _ = proc.communicate(timeout=5)
            except Exception:
                stdout = ""
            raise ProviderError("Qoder CLI 响应超时。", code="cli_timeout", status=504) from None
        err_file.seek(0)
        stderr = err_file.read().decode("utf-8", "replace")
    return proc.returncode, stdout or "", stderr or ""


def list_cli_models(cli_path, region, token="", timeout=15):
    env = dict(os.environ)
    if token:
        env[token_env_name(region)] = token
    env.pop("PYTHONPATH", None)
    code, stdout, stderr = run_cli_simple(cli_path, ["--list-models"], env, tempfile.gettempdir(), timeout=timeout)
    combined = (stdout or "") + "\n" + (stderr or "")
    if code != 0 or re.search(r"(?im)^(?:Not logged in|Failed |Error:)", combined):
        raise ProviderError("Qoder CLI 读取模型失败：%s" % mask_text(combined, 240), code="cli_models_failed", status=502)
    models = active_cli_models(stdout)
    return models


def build_attachment_text(payload):
    return json.dumps({
        "model": payload.get("model") or "",
        "messages": payload.get("messages") or [],
        "stream": True,
    }, ensure_ascii=False, indent=2)


def build_positional_prompt(payload):
    parts = []
    for message in payload.get("messages") or []:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, list):
            content = "\n".join(str(part.get("text", "")) for part in content
                                if isinstance(part, dict) and part.get("type") in ("text", "input_text"))
        parts.append("%s: %s" % (str(message.get("role") or "user").upper(), content or ""))
    return "\n\n".join(parts)


class StreamSnapshotTracker:
    """Qoder CLI 的 assistant 事件是累积快照；这里按 message.id + 文本块索引还原增量。"""

    def __init__(self):
        self.last_message_id = None
        self.block_lengths = []
        self.fallback_text = ""
        self.usage = None
        self.saw_delta = False

    def _capture_usage(self, record):
        usage = record.get("usage") if isinstance(record, dict) else None
        if not isinstance(usage, dict):
            return
        prompt = usage.get("prompt_tokens", usage.get("input_tokens", 0)) or 0
        completion = usage.get("completion_tokens", usage.get("output_tokens", 0)) or 0
        if prompt or completion:
            self.usage = {
                "prompt_tokens": int(prompt), "completion_tokens": int(completion),
                "total_tokens": int(usage.get("total_tokens", prompt + completion) or (prompt + completion)),
            }

    def push(self, record):
        if not isinstance(record, dict):
            return []
        self._capture_usage(record)
        if record.get("type") == "result":
            if isinstance(record.get("result"), str) and record["result"]:
                self.fallback_text = record["result"]
            return []
        if record.get("type") != "assistant":
            return []
        message = record.get("message")
        message = message if isinstance(message, dict) else {}
        message_id = message.get("id")
        if message_id != self.last_message_id:
            self.last_message_id = message_id
            self.block_lengths = []
        content = message.get("content")
        if isinstance(content, list):
            texts = [str(block.get("text", "")) for block in content
                     if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)]
            if texts:
                if len(texts) < len(self.block_lengths):
                    self.block_lengths = []
                deltas = []
                for index, text in enumerate(texts):
                    previous = self.block_lengths[index] if index < len(self.block_lengths) else 0
                    if index < len(self.block_lengths):
                        self.block_lengths[index] = len(text)
                    else:
                        self.block_lengths.append(len(text))
                    if len(text) > previous:
                        deltas.append(text[previous:])
                if deltas:
                    self.saw_delta = True
                return deltas
        for key in ("delta", "text"):
            value = record.get(key)
            if isinstance(value, str) and value:
                self.saw_delta = True
                return [value]
        return []

    def finish(self):
        if not self.saw_delta and self.fallback_text:
            self.saw_delta = True
            return [self.fallback_text]
        return []
