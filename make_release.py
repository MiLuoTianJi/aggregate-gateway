"""生成聚合网关 0.3.0 源码包、第三方许可清单与桌面 EXE。"""
from __future__ import annotations

import hashlib
import importlib.metadata as metadata
import platform
import shutil
import sys
import zipfile
from pathlib import Path

root = Path(__file__).resolve().parent
bridge_root = root.parent
out = bridge_root / "outputs"
out.mkdir(parents=True, exist_ok=True)

LEGACY_OUTPUTS = (
    "Agent-Bridge-0.3.0-源码.zip",
    "Agent-Bridge-0.3.0-第三方许可.txt",
    "Agent-Bridge-0.3.0.exe",
    "Agent-Bridge-Desktop.exe",
    "Agent-Bridge-Desktop.sha256",
    "Agent-Bridge-Desktop-更新说明.md",
)


def prune_legacy():
    """Remove artifacts from the pre-rename release layout."""
    for base in (out, bridge_root):
        for name in LEGACY_OUTPUTS:
            path = base / name
            if not path.is_file():
                continue
            try:
                path.unlink()
                print("已移除旧版文件：%s" % path)
            except PermissionError:
                print("旧版文件正被占用，关闭旧窗口后请手动删除：%s" % path)


prune_legacy()

notice_name = "聚合网关-0.3.0-第三方许可.txt"
notice_lines = [
    "Third-party notices — 聚合网关 0.3.0\n",
    "WorkBuddy resolver source MIT license:\n",
    (root / "LICENSE-WorkBuddy-Shared-Model.txt").read_text(encoding="utf-8"),
]

packages = [
    "cryptography", "cffi", "pycparser", "pyyaml", "tomlkit", "packaging",
    "pyinstaller", "pyinstaller-hooks-contrib", "altgraph", "typing-extensions",
    "pywebview", "pythonnet", "clr-loader", "proxy_tools", "bottle",
]
for name in packages:
    try:
        dist = metadata.distribution(name)
    except metadata.PackageNotFoundError:
        continue
    notice_lines.append("\n\n" + "=" * 72 + "\n" + name + " " + dist.version + "\n")
    for item in dist.files or []:
        label = str(item).lower()
        if ".dist-info/" in label and any(word in label for word in ["license", "copying", "notice"]):
            path = dist.locate_file(item)
            if path.is_file():
                notice_lines.append("\n" + str(item) + "\n" + path.read_text(encoding="utf-8", errors="replace"))

python_license = Path(sys.base_prefix) / "LICENSE.txt"
if python_license.exists():
    notice_lines.append("\nPython " + platform.python_version() + "\n" + python_license.read_text(encoding="utf-8", errors="replace"))

notice_text = "\n".join(notice_lines)
(out / notice_name).write_text(notice_text, encoding="utf-8")
(bridge_root / notice_name).write_text(notice_text, encoding="utf-8")

archive_path = out / "聚合网关-0.3.0-源码.zip"
with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
    files = [
        "app.py", "Agent-Bridge.spec", "make_release.py", "requirements.txt", "version_info.txt",
        "使用说明.md", "app.ico", "app-icon.svg", "LICENSE-WorkBuddy-Shared-Model.txt",
    ]
    files += [p.relative_to(root).as_posix() for p in root.glob("bridge/**/*.py")]
    files += [p.relative_to(root).as_posix() for p in (root / "bridge" / "web").rglob("*") if p.is_file()]
    files += [p.relative_to(root).as_posix() for p in (root / "docs").rglob("*") if p.is_file()]
    files += [p.relative_to(root).as_posix() for p in (root / "tests").glob("test_*.py")]
    files += [p.relative_to(root).as_posix() for p in (root / "tools").glob("*.py")]
    for relative in sorted(set(files)):
        path = root / relative
        if path.is_file():
            archive.write(path, "聚合网关-0.3.0/" + relative)
    archive.write(out / notice_name, "聚合网关-0.3.0/第三方许可.txt")

exe_source = root / "dist" / "Aggregate-Gateway.exe"
exe_target = out / "聚合网关.exe"
if exe_source.exists():
    for target in (exe_target, out / "Aggregate-Gateway.exe", bridge_root / "聚合网关.exe"):
        try:
            shutil.copy2(exe_source, target)
        except PermissionError:
            print("目标被占用，无法覆盖：%s" % target)
    if exe_target.is_file():
        digest = hashlib.sha256(exe_target.read_bytes()).hexdigest()
        (out / "聚合网关.sha256").write_text(digest + "  聚合网关.exe\n", encoding="utf-8")
        print("SHA256：%s" % digest)

print("源码包：%s" % archive_path)
print("第三方许可：%s" % (out / notice_name))
print("EXE：%s" % (exe_target if exe_source.exists() else "未构建，先运行 pyinstaller Agent-Bridge.spec"))
