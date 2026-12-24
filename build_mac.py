"""在 macOS 上构建「聚合网关.app」并打包为 zip（也可由 GitHub Actions 调用）。

用法（在 macOS 终端执行）：
    python3 build_mac.py

脚本会自动完成：
1. 用系统自带 sips / iconutil 把 app.ico 转成 app.icns；
2. 调用 PyInstaller 按 Aggregate-Gateway-Mac.spec 构建 .app；
3. 对 .app 做 ad-hoc 签名（未使用 Apple 开发者证书，仅保证本机结构完整）；
4. 用 ditto 打包 dist/聚合网关-macOS-<架构>.zip（保留 macOS 元数据）。
"""
from __future__ import annotations

import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def run(cmd, **kwargs):
    print("+", " ".join(str(part) for part in cmd), flush=True)
    subprocess.run([str(part) for part in cmd], cwd=str(ROOT), check=True, **kwargs)


def make_icns() -> Path:
    target = ROOT / "app.icns"
    src = ROOT / "app.ico"
    with tempfile.TemporaryDirectory(prefix="ab-icns-") as tmp:
        iconset = Path(tmp) / "app.iconset"
        iconset.mkdir(parents=True, exist_ok=True)
        sizes = [16, 32, 128, 256, 512]
        # sips 支持直接读取 ico 的位图帧并缩放到指定尺寸
        for size in sizes:
            for scale in (1, 2):
                px = size * scale
                name = f"icon_{size}x{size}{'@2x' if scale == 2 else ''}.png"
                run(["sips", "-s", "format", "png", "-z", str(px), str(px), src, "--out", iconset / name],
                    stdout=subprocess.DEVNULL)
        run(["iconutil", "-c", "icns", iconset, "-o", target])
    return target


def main():
    if sys.platform != "darwin":
        print("错误：macOS 应用只能在 macOS 上构建（当前系统：%s）。" % sys.platform)
        return 1
    make_icns()
    run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "Aggregate-Gateway-Mac.spec"])

    app_bundle = ROOT / "dist" / "聚合网关.app"
    if not app_bundle.exists():
        print("未找到产物：%s" % app_bundle)
        return 1

    # ad-hoc 签名，避免未签名 bundle 在部分 macOS 版本上直接报错损坏
    run(["codesign", "--force", "--deep", "--sign", "-", app_bundle])

    machine = platform.machine()  # arm64 或 x86_64
    out_zip = ROOT / "dist" / f"聚合网关-macOS-{machine}.zip"
    if out_zip.exists():
        out_zip.unlink()
    run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", app_bundle, out_zip])

    # 冒烟测试：--version 应立即正常退出（0），不启动窗口
    binary = app_bundle / "Contents" / "MacOS" / "Aggregate-Gateway"
    run([binary, "--version"])

    print("\n打包完成：")
    print("  APP：%s" % app_bundle)
    print("  ZIP：%s" % out_zip)
    print("提示：未使用 Apple 开发者证书公证，首次打开如提示无法验证开发者，")
    print("      请执行：xattr -cr '%s' 或在「系统设置 -> 隐私与安全性」中允许打开。" % app_bundle)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
