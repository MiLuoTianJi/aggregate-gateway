"""本机应用发现：注册表卸载表 + 常见目录 + 全盘根目录兜底。"""
from __future__ import annotations

import glob
import json
import os
import re
import string


def _expand(path):
    path = str(path or "")
    for key, value in (
        ("{LOCALAPPDATA}", os.environ.get("LOCALAPPDATA") or ""),
        ("{APPDATA}", os.environ.get("APPDATA") or ""),
        ("{PROGRAMFILES}", os.environ.get("ProgramFiles") or ""),
        ("{PROGRAMFILESX86}", os.environ.get("ProgramFiles(x86)") or ""),
        ("{USERPROFILE}", os.path.expanduser("~")),
    ):
        path = path.replace(key, value)
    return os.path.expandvars(path)


def drive_letters():
    if os.name != "nt":
        return []
    try:
        import ctypes
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        if not mask:
            return []
        return [chr(ord("A") + i) for i in range(26) if mask & (1 << i)]
    except Exception:
        return list(string.ascii_uppercase)


def registry_installs(keywords):
    """扫描卸载表，返回 [{name, install_location, display_icon}]。keywords 小写子串列表。"""
    out = []
    try:
        import winreg
    except Exception:
        return out
    roots = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    keywords = tuple(k.lower() for k in keywords)
    for root, sub in roots:
        try:
            key = winreg.OpenKey(root, sub)
        except Exception:
            continue
        index = 0
        while True:
            try:
                sub_name = winreg.EnumKey(key, index)
                index += 1
            except OSError:
                break
            try:
                child = winreg.OpenKey(key, sub_name)
                try:
                    name = str(winreg.QueryValueEx(child, "DisplayName")[0])
                except Exception:
                    name = ""
                low = name.lower()
                if not any(k in low for k in keywords):
                    continue
                try:
                    install_location = str(winreg.QueryValueEx(child, "InstallLocation")[0] or "")
                except Exception:
                    install_location = ""
                try:
                    display_icon = str(winreg.QueryValueEx(child, "DisplayIcon")[0] or "")
                except Exception:
                    display_icon = ""
                out.append({
                    "name": name,
                    "install_location": install_location.strip().strip('"'),
                    "display_icon": display_icon.strip().strip('"'),
                })
            except Exception:
                pass
        try:
            winreg.CloseKey(key)
        except Exception:
            pass
    return out


def expand_patterns(patterns):
    """展开含通配符/环境变量的路径模板，返回去重后的现存文件列表（保序）。"""
    out, seen = [], set()
    for pattern in patterns:
        expanded = _expand(pattern)
        if not expanded:
            continue
        matches = glob.glob(expanded) if "*" in expanded or "?" in expanded else [expanded]
        for match in matches:
            if os.path.isfile(match):
                normalized = os.path.normcase(os.path.abspath(match))
                if normalized not in seen:
                    seen.add(normalized)
                    out.append(os.path.abspath(match))
    return out


def version_tuple(path):
    """从路径中的版本目录（如 versions/5.12.5/）提取可比较的版本元组。"""
    for part in reversed(re.split(r"[\\/]+", str(path))):
        if re.fullmatch(r"[vV]?\d+(\.\d+){1,3}([-.][A-Za-z0-9]+)?", part):
            return tuple(int(x) for x in re.findall(r"\d+", part))
    return ()


def newest_first(paths):
    return sorted(paths, key=lambda p: (version_tuple(p), p.lower()), reverse=True)


def read_json_file(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def read_text_file(path, limit=4 * 1024 * 1024):
    try:
        if os.path.getsize(path) > limit:
            return ""
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


def home_dir():
    return os.path.expanduser("~")


def appdata_dir():
    return os.environ.get("APPDATA") or os.path.join(home_dir(), "AppData", "Roaming")


def localappdata_dir():
    return os.environ.get("LOCALAPPDATA") or os.path.join(home_dir(), "AppData", "Local")
