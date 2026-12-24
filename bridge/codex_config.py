"""Reversible, comment-preserving Codex provider configuration (Agent Bridge).

No credentials are read or written by this module. Callers must invoke the
mutation functions only after an explicit UI action. Requires tomlkit.
"""

import hashlib
import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import tomlkit

PROVIDER_ID = "agent_bridge"
DEFAULT_ENV_NAME = "AGENT_BRIDGE_API_KEY"


class ConfigError(RuntimeError):
    """A configuration could not be safely changed."""


class ConfigChangedError(ConfigError):
    """The user changed configuration after the app's last write."""


def default_config_path(environ=None, home=None):
    """Return the user config path without opening config or auth files."""
    env = os.environ if environ is None else environ
    root = env.get("CODEX_HOME")
    if root:
        return Path(root).expanduser().resolve() / "config.toml"
    return Path(home if home is not None else Path.home()) / ".codex" / "config.toml"


def manifest_path(config_path):
    config_path = Path(config_path).expanduser().resolve()
    return config_path.with_name(config_path.name + ".agent-bridge.restore.json")


def _digest(data):
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _read_optional(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".agent-bridge-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as target:
            target.write(data)
            target.flush()
            os.fsync(target.fileno())
        os.chmod(name, 0o600)
        os.replace(name, str(path))
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _same_path(left, right):
    return os.path.normcase(str(Path(left).resolve())) == os.path.normcase(str(Path(right).resolve()))


def _validate_record(config_path, record):
    if not isinstance(record, dict) or record.get("version") != 1:
        raise ConfigError("还原记录格式无效，未修改 Codex 配置。")
    if not _same_path(record.get("config_path", ""), config_path):
        raise ConfigError("还原记录与当前 Codex 配置路径不匹配。")
    if type(record.get("original_exists")) is not bool:
        raise ConfigError("还原记录缺少原始文件状态。")
    if record["original_exists"]:
        backup = Path(record.get("backup_path", "")).resolve()
        backup_dir = config_path.parent / "agent-bridge-backups"
        if not _same_path(backup.parent, backup_dir):
            raise ConfigError("备份路径不属于本应用的备份目录。")
        data = _read_optional(backup)
        if data is None or _digest(data) != record.get("original_sha256"):
            raise ConfigError("原始配置备份缺失或内容已改变，未修改 Codex 配置。")
    elif record.get("backup_path") is not None or record.get("original_sha256") is not None:
        raise ConfigError("还原记录的原始文件状态不一致。")
    applied = record.get("applied_sha256")
    if not isinstance(applied, str) or len(applied) != 64:
        raise ConfigError("还原记录缺少有效的配置校验值。")
    return record


def load_restore_record(config_path):
    """Load the app-owned record, or None if the provider was never applied."""
    path = Path(config_path).expanduser().resolve()
    raw = _read_optional(manifest_path(path))
    if raw is None:
        return None
    try:
        record = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise ConfigError("无法读取配置还原记录；原配置未修改。") from exc
    return _validate_record(path, record)


def _render_config(original, base_url, model, env_name):
    try:
        text = original.decode("utf-8-sig") if original is not None else ""
        document = tomlkit.parse(text)
    except (ValueError, UnicodeError) as exc:
        raise ConfigError("Codex 配置不是有效的 UTF-8 TOML；请先修复，应用未写入任何内容。") from exc
    document["model"] = model
    document["model_provider"] = PROVIDER_ID
    document["web_search"] = "disabled"
    if "model_providers" not in document:
        document["model_providers"] = tomlkit.table()
    providers = document["model_providers"]
    if not isinstance(providers, dict):
        raise ConfigError("Codex 的 model_providers 配置必须是表格，未写入任何内容。")
    provider = tomlkit.table()
    provider.add("name", "Agent Bridge")
    provider.add("base_url", base_url.rstrip("/"))
    provider.add("wire_api", "responses")
    provider.add("env_key", env_name)
    providers[PROVIDER_ID] = provider
    rendered = tomlkit.dumps(document)
    if original is not None and b"\r\n" in original:
        rendered = rendered.replace("\r\n", "\n").replace("\n", "\r\n")
    result = rendered.encode("utf-8")
    if original is not None and original.startswith(b"\xef\xbb\xbf"):
        result = b"\xef\xbb\xbf" + result
    return result


def apply_config(config_path, base_url, model, env_name=DEFAULT_ENV_NAME):
    """Apply a local provider and save an exact, reusable original backup.

    Repeated applies preserve the *first* original file. A pending record is
    saved before the config write so an interruption remains recoverable.
    """
    path = Path(config_path).expanduser().resolve()
    parsed_url = urlparse(base_url)
    if parsed_url.scheme != "http" or parsed_url.hostname != "127.0.0.1":
        raise ConfigError("本应用只允许连接本机 127.0.0.1 网关。")
    if parsed_url.username or parsed_url.password or parsed_url.query or parsed_url.fragment:
        raise ConfigError("本地网关地址包含不支持的字段。")
    if not isinstance(model, str) or not model.strip() or "\n" in model or "\r" in model:
        raise ConfigError("请选择有效的模型 ID。")
    if not isinstance(env_name, str) or not env_name.replace("_", "a").isalnum() or not env_name.isascii():
        raise ConfigError("本地密钥环境变量名称无效。")
    current = _read_optional(path)
    old_record_bytes = _read_optional(manifest_path(path))
    record = load_restore_record(path)
    if record is not None:
        allowed = {record["applied_sha256"]}
        if "pending_previous_sha256" in record:
            allowed.add(record["pending_previous_sha256"])
        if _digest(current) not in allowed:
            raise ConfigChangedError("Codex 配置在连接后被其他程序或手动修改，应用不会覆盖这些修改。")
    # Parse and validate before making backup directories or any writes.
    rendered = _render_config(current, base_url, model, env_name)
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    if record is None:
        backup = None
        if current is not None:
            backup = path.parent / "agent-bridge-backups" / (path.name + "." + now + "." + uuid.uuid4().hex[:8] + ".bak")
            _atomic_write(backup, current)
        record = {
            "version": 1,
            "config_path": str(path),
            "original_exists": current is not None,
            "backup_path": str(backup) if backup is not None else None,
            "original_sha256": _digest(current),
            "created_at": now,
        }
    record = dict(record)
    record.update({
        "applied_sha256": _digest(rendered),
        "pending_previous_sha256": _digest(current),
        "updated_at": now,
        "provider_id": PROVIDER_ID,
    })
    # Do not clobber a concurrent edit between the read and backup.
    if _read_optional(path) != current:
        raise ConfigChangedError("Codex 配置刚刚发生变化，请重试；未覆盖新内容。")
    _atomic_write(manifest_path(path), _json_bytes(record))
    try:
        _atomic_write(path, rendered)
    except OSError:
        if old_record_bytes is None:
            manifest_path(path).unlink(missing_ok=True)
        else:
            _atomic_write(manifest_path(path), old_record_bytes)
        raise
    final_record = dict(record)
    final_record.pop("pending_previous_sha256", None)
    try:
        _atomic_write(manifest_path(path), _json_bytes(final_record))
        return final_record
    except OSError:
        # The pending manifest still describes both sides of this write.
        return record


def restore_config(config_path, record=None):
    """Restore original bytes (or original absence), refusing subsequent edits.

    Returns True when a file was restored/removed, False when already original
    or no restore record exists. Backup files are retained for manual recovery.
    """
    path = Path(config_path).expanduser().resolve()
    record = load_restore_record(path) if record is None else _validate_record(path, record)
    if record is None:
        return False
    current = _read_optional(path)
    current_hash = _digest(current)
    original_hash = record.get("original_sha256")
    if current_hash == original_hash and (current is not None) == record["original_exists"]:
        manifest_path(path).unlink(missing_ok=True)
        return False
    allowed = {record["applied_sha256"]}
    if "pending_previous_sha256" in record:
        allowed.add(record["pending_previous_sha256"])
    if current_hash not in allowed:
        raise ConfigChangedError("Codex 配置在连接后被其他程序或手动修改，为保留这些修改，自动还原已停止。")
    original = Path(record["backup_path"]).read_bytes() if record["original_exists"] else None
    if _read_optional(path) != current:
        raise ConfigChangedError("Codex 配置刚刚发生变化，请重试；未覆盖新内容。")
    if original is not None:
        _atomic_write(path, original)
    else:
        path.unlink(missing_ok=True)
    manifest_path(path).unlink(missing_ok=True)
    return True
