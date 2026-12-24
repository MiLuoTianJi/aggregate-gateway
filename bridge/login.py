"""登录中心：唤起官方登录 + 凭据变化检测 + 自动接管。

设计约束（重要）：
  - 各上游没有公开的扫码授权/device-code 端点，二维码由官方客户端生成。
    因此二维码内容只是「官方登录 / API Key 控制台」链接，用来在手机或浏览器
    打开官方页面；真正的登录态由官方客户端在本机写入凭据文件。
  - 唤起只使用来自 provider.scan() 的已发现路径，或产品白名单内的 CLI 名称；
    绝不执行前端传入的任意命令，不使用 shell。
  - 凭据变化通过文件指纹（mtime_ns, size）检测；发生变化后由调用方触发 connect("auto")。
"""
from __future__ import annotations

import io
import os
import subprocess
import time
from urllib.parse import quote

from .util import ProviderError, mask_text

# 登录类型：
#   desktop —— 唤起官方桌面客户端，用户在其内扫码/登录；监控本机凭据文件
#   cli     —— 官方 CLI 登录（TUI），展示可复制命令；监控 CLI 凭据目录
#   apikey  —— 打开官方 API Key 控制台（二维码 + 链接），用户复制 Key 回填
#   none    —— 无需登录（本地服务 / 自定义）
_LOGIN_PLANS = {
    "workbuddy-cn": {
        "kind": "desktop", "app_key": "workbuddy-cn",
        "qr_url": "https://www.workbuddy.cn/",
        "steps": [
            "点击「打开官方客户端」，在 WorkBuddy 国内版窗口完成扫码登录。",
            "登录后本程序会自动检测到新的本机凭据并接入；也可点「检测并连接」。",
        ],
        "watch": ["localauth:workbuddy-desktop.info", "homeauth:workbuddy-desktop.info"],
    },
    "workbuddy-intl": {
        "kind": "desktop", "app_key": "workbuddy-intl",
        "qr_url": "https://www.workbuddy.ai/",
        "steps": [
            "点击「打开官方客户端」，在 WorkBuddy 国际版窗口完成扫码登录。",
            "登录后本程序会自动检测到新的本机凭据并接入；也可点「检测并连接」。",
        ],
        "watch": ["localauth:workbuddy-desktop-ai.info", "homeauth:workbuddy-desktop-ai.info"],
    },
    "trae-cn": {
        "kind": "desktop", "app_key": "trae-cn",
        "qr_url": "https://www.trae.cn/",
        "steps": [
            "点击「打开官方客户端」，在 Trae 国内版完成登录。",
            "登录后本程序会自动检测 storage.json 变化并接入；也可点「检测并连接」。",
        ],
        "watch": ["trae:cn:storage", "trae:cn:jwt"],
    },
    "trae-intl": {
        "kind": "desktop", "app_key": "trae-intl",
        "qr_url": "https://www.trae.ai/",
        "steps": [
            "点击「打开官方客户端」，在 Trae 国际版完成登录。",
            "登录后本程序会自动检测 storage.json 变化并接入；也可点「检测并连接」。",
        ],
        "watch": ["trae:intl:storage", "trae:intl:jwt"],
    },
    "deepseek": {
        "kind": "desktop", "app_key": "deepseek",
        "qr_url": "https://platform.deepseek.com/",
        "steps": [
            "点击「打开官方客户端」，在 DeepSeek Harness 完成登录。",
            "登录后本程序会自动检测 .credentials.yaml 变化并接入；也可点「检测并连接」。",
        ],
        "watch": ["ds:credentials"],
    },
    "qoder-cn": {
        "kind": "cli", "app_key": "qoder-cn", "cli": "qoderclicn",
        "qr_url": "https://qoder.cn/",
        "login_command": "qoderclicn",
        "steps": [
            "在终端运行 qoderclicn，进入 TUI 后输入 /login 完成扫码登录。",
            "如未自动识别 CLI，可在「手动配置」里指定 CLI 路径。",
            "登录成功后点「检测并连接」，本程序会复用 CLI 登录态接入。",
        ],
        "watch": ["qoder:cn:home"],
    },
    "qoder-intl": {
        "kind": "cli", "app_key": "qoder-intl", "cli": "qodercli",
        "qr_url": "https://qoder.com/",
        "login_command": "qodercli",
        "steps": [
            "在终端运行 qodercli，进入 TUI 后输入 /login 完成扫码登录。",
            "如未自动识别 CLI，可在「手动配置」里指定 CLI 路径。",
            "登录成功后点「检测并连接」，本程序会复用 CLI 登录态接入。",
        ],
        "watch": ["qoder:intl:home"],
    },
    "openai": {"kind": "apikey", "qr_url": "https://platform.openai.com/api-keys", "env": "OPENAI_API_KEY",
               "steps": ["用手机扫码打开 OpenAI API Keys 页面，登录并创建 Key。", "把 Key 粘贴到「手动配置」并保存；或设置环境变量 OPENAI_API_KEY 后点「检测并连接」。"]},
    "anthropic": {"kind": "apikey", "qr_url": "https://console.anthropic.com/settings/keys", "env": "ANTHROPIC_API_KEY",
                  "steps": ["扫码打开 Anthropic Console，创建 API Key。", "把 Key 粘贴到「手动配置」；或设置 ANTHROPIC_API_KEY 环境变量后点「检测并连接」。"]},
    "gemini": {"kind": "apikey", "qr_url": "https://aistudio.google.com/apikey", "env": "GEMINI_API_KEY",
               "steps": ["扫码打开 Google AI Studio，创建 API Key。", "把 Key 粘贴到「手动配置」；或设置 GEMINI_API_KEY / GOOGLE_API_KEY 后点「检测并连接」。"]},
    "qwen": {"kind": "apikey", "qr_url": "https://dashscope.console.aliyun.com/apiKey", "env": "DASHSCOPE_API_KEY",
             "steps": ["扫码打开阿里云百炼，创建 API Key。", "把 Key 粘贴到「手动配置」；或设置 DASHSCOPE_API_KEY 后点「检测并连接」。"]},
    "kimi": {"kind": "apikey", "qr_url": "https://platform.moonshot.cn/console/api-keys", "env": "MOONSHOT_API_KEY",
             "steps": ["扫码打开 Moonshot 开放平台，创建 API Key。", "把 Key 粘贴到「手动配置」；或设置 MOONSHOT_API_KEY 后点「检测并连接」。"]},
    "zhipu": {"kind": "apikey", "qr_url": "https://open.bigmodel.cn/usercenter/apikeys", "env": "ZHIPUAI_API_KEY",
              "steps": ["扫码打开智谱开放平台，创建 API Key。", "把 Key 粘贴到「手动配置」；或设置 ZHIPUAI_API_KEY 后点「检测并连接」。"]},
    "opencode": {"kind": "apikey", "qr_url": "https://opencode.ai/", "env": "OPENCODE_API_KEY",
                 "steps": ["在终端运行 opencode auth login 登录 OpenCode 官方账号（凭据会保存在本机 OpenCode 数据库中）。",
                           "也可设置环境变量 OPENCODE_API_KEY 后点「检测并连接」。"]},
    "ollama": {"kind": "none", "steps": ["本机模型服务无需登录，确保 Ollama 已启动即可。"]},
    "lmstudio": {"kind": "none", "steps": ["本机模型服务无需登录，确保 LM Studio Local Server 已启动。"]},
}

# 允许被唤起的可执行文件基本名白名单（防止任意命令执行）。
_APP_NAME_ALLOWLIST = {
    "workbuddy": ("workbuddy.exe", "workbuddyai.exe", "workbuddy-app.exe", "workbuddyai-app.exe"),
    "trae": ("trae.exe", "trae cn.exe"),
    "deepseek": ("deepseek harness.exe",),
}
_CLI_ALLOWLIST = {"qoderclicn", "qodercli"}

def _plan_for(provider):
    return _LOGIN_PLANS.get(getattr(provider, 'key', '')) or getattr(provider, 'login_plan_data', None) or {
        'kind': 'none', 'steps': ['该产品无需登录。']}


def _localauth_dir():
    from .discovery import localappdata_dir
    return os.path.join(localappdata_dir(), "CodeBuddyExtension", "Data", "Public", "auth")


def _homeauth_dir():
    from .discovery import home_dir
    return os.path.join(home_dir(), ".workbuddy", "auth")


def _resolve_watch(spec, settings):
    """把凭据标识解析成实际文件路径列表。"""
    from .discovery import home_dir
    from .providers.deepseek import dsh_home
    from .providers.qoder import qoder_paths
    from .providers.trae import trae_paths

    paths = []
    if spec.startswith("localauth:"):
        paths.append(os.path.join(_localauth_dir(), spec.split(":", 1)[1]))
    elif spec.startswith("homeauth:"):
        paths.append(os.path.join(_homeauth_dir(), spec.split(":", 1)[1]))
    elif spec.startswith("trae:"):
        _, region, which = spec.split(":", 2)
        p = trae_paths(region)
        paths.append(p["storage"] if which == "storage" else p["jwtFile"])
    elif spec == "ds:credentials":
        paths.append(os.path.join(dsh_home(), ".credentials.yaml"))
    elif spec.startswith("qoder:"):
        region = spec.split(":", 1)[1]
        p = qoder_paths(region)
        paths.extend([p["stateDb"], p["storage"], os.path.join(p["home"], "config.toml"),
                      os.path.join(home_dir(), ".qoderworkcn" if region == "CN" else ".qoder", "auth.json")])
    return [p for p in paths if p]


def _fingerprint(paths):
    items = []
    for path in paths:
        try:
            st = os.stat(path)
            items.append((os.path.normcase(path), st.st_mtime_ns, st.st_size))
        except OSError:
            items.append((os.path.normcase(path), -1, -1))
    return sorted(items)


def qr_svg(url, box_size=5, border=2):
    """生成二维码 SVG 字符串（纯 qrcode，无 PIL 依赖）。"""
    if not url:
        return ""
    try:
        import qrcode
        from qrcode.image.svg import SvgPathImage
        qr = qrcode.QRCode(box_size=box_size, border=border)
        qr.add_data(url)
        qr.make(fit=True)
        image = qr.make_image(image_factory=SvgPathImage)
        buf = io.BytesIO()
        image.save(buf)
        return buf.getvalue().decode("utf-8")
    except Exception as exc:
        raise ProviderError("生成二维码失败：%s" % mask_text(exc, 160), code="qr_failed") from None


def login_plan(provider):
    """返回某产品的登录方案（含二维码 SVG、步骤、状态文案）。"""
    key = getattr(provider, "key", "")
    plan = _plan_for(provider)
    kind = plan["kind"]
    result = {
        "key": key, "kind": kind,
        "steps": list(plan.get("steps") or []),
        "qrUrl": plan.get("qr_url", ""),
        "loginCommand": plan.get("login_command", ""),
        "env": plan.get("env", ""),
    }
    if plan.get("qr_url"):
        result["qrSvg"] = qr_svg(plan["qr_url"])
    # 唤起能力：仅当发现合法目标时才可执行。
    launch = _launch_target(provider, plan)
    result["canLaunch"] = bool(launch)
    result["launchLabel"] = _launch_label(kind, launch)
    return result


def _launch_target(provider, plan):
    """返回 (argv, label)；只使用 scan() 发现的合法路径或白名单 CLI。"""
    kind = plan.get("kind")
    if kind == "desktop":
        try:
            scan = provider.scan() or {}
        except Exception:
            scan = {}
        app = str(scan.get("appPath") or "")
        if not app or not os.path.isfile(app):
            return None
        base = os.path.basename(app).lower()
        family = getattr(provider, "family", "")
        allow = _APP_NAME_ALLOWLIST.get(family, ())
        if not allow and getattr(provider, 'integration', '') == 'catalog':
            allow = tuple(name.lower() for name in provider.spec.get('exes', ()))
        if not allow or base not in allow:
            return None
        return ([app], "打开官方客户端")
    if kind == "cli":
        cli = plan.get("cli") or ""
        if cli not in _CLI_ALLOWLIST:
            return None
        from .qoder_cli import find_qoder_cli
        region = "CN" if getattr(provider, "region", "") == "CN" else "INTL"
        found = find_qoder_cli(region)
        return ([found], "打开官方 CLI") if found and os.path.isfile(found) else None
    return None


def _launch_label(kind, launch):
    return launch[1] if launch else ("打开官方页面" if kind == "apikey" else "")


def launch_login(provider):
    """唤起官方登录入口。返回 {launched, message}。"""
    key = getattr(provider, "key", "")
    plan = _plan_for(provider)
    launch = _launch_target(provider, plan)
    if launch:
        try:
            argv = launch[0]
            creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen(argv, shell=False, cwd=os.path.dirname(argv[0]) or None,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=creationflags if os.name == "nt" else 0)
            return {"launched": True, "message": "已唤起官方登录程序，请在打开的窗口中完成登录。"}
        except Exception as exc:
            return {"launched": False, "message": "唤起失败：%s。请按步骤手动登录。" % mask_text(exc, 160)}
    if plan.get("kind") == "apikey" and plan.get("qr_url"):
        return {"launched": False, "message": "请手动打开官方页面或扫描二维码：%s" % plan["qr_url"],
                "url": plan["qr_url"]}
    if plan.get("kind") == "cli":
        command = plan.get("login_command", "")
        return {"launched": False, "message": "请在终端运行 `%s`，进入后输入 /login 登录。" % command}
    return {"launched": False, "message": "请按步骤完成登录。"}


def credential_fingerprint(provider):
    """返回当前凭据指纹，用于前端检测变化。"""
    key = getattr(provider, "key", "")
    plan = _plan_for(provider)
    specs = plan.get("watch") or []
    paths = []
    for spec in specs:
        paths.extend(_resolve_watch(spec, None))
    # 环境变量型 API Key：用令牌存在性作为指纹（不回传令牌本身）。
    env_name = plan.get("env")
    env_present = bool(os.environ.get(env_name)) if env_name else False
    return {
        "fingerprint": _fingerprint(paths),
        "envPresent": env_present,
        "checkedAt": time.time(),
    }


def fingerprint_changed(previous, current):
    """比较两次指纹是否发生变化。"""
    if not isinstance(previous, dict) or not isinstance(current, dict):
        return False
    if previous.get("fingerprint") != current.get("fingerprint"):
        return True
    if bool(previous.get("envPresent")) != bool(current.get("envPresent")):
        return True
    return False
