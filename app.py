"""聚合网关 0.3.0 启动入口。

用法：
    python app.py               启动本地控制台与网关（默认 http://127.0.0.1:18792）
    python app.py --no-browser  不自动打开浏览器
    python app.py --desktop     使用原生桌面窗口打开控制台
    python app.py --browser     强制使用浏览器打开控制台
    python app.py --port 18792  指定端口
    python app.py --demo        演示模式（使用临时数据目录，不读取真实账号）
    python app.py --no-auto-connect  启动时不自动扫描本机产品与 API Key
"""
from __future__ import annotations

import argparse
import io
import sys
import tempfile
import time
import webbrowser

from bridge import __version__
from bridge.desktop import run as run_desktop
from bridge.providers import ProviderManager
from bridge.server import BridgeServer
from bridge.store import StateStore


def build_parser():
    parser = argparse.ArgumentParser(description="聚合网关 — 把多个 Agent 产品接成统一模型 API")
    parser.add_argument("--port", type=int, default=18792, help="本地服务端口（默认 18792）")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    parser.add_argument("--desktop", action="store_true", help="使用原生桌面窗口打开控制台")
    parser.add_argument("--browser", action="store_true", help="强制使用浏览器打开控制台")
    parser.add_argument("--demo", action="store_true", help="演示模式：使用临时目录，不读取真实登录信息")
    parser.add_argument("--no-auto-connect", action="store_true", help="启动时不自动扫描本机产品与 API Key")
    parser.add_argument("--version", action="version", version="聚合网关 " + __version__)
    return parser


def main(argv=None):
    # Windowed PyInstaller bootloaders expose stdout/stderr as None. argparse
    # writes --help/--version there, so provide in-memory streams instead of
    # allowing a hidden GUI exception dialog to block process exit.
    if getattr(sys, "frozen", False):
        if sys.stdout is None:
            sys.stdout = io.StringIO()
        if sys.stderr is None:
            sys.stderr = io.StringIO()
    args = build_parser().parse_args(argv)
    demo_dir = tempfile.TemporaryDirectory(prefix="agent-bridge-demo-") if args.demo else None
    store = StateStore(root=demo_dir.name if demo_dir else None, demo=args.demo)
    manager = ProviderManager(store)
    server = None
    last_error = None
    for port in range(args.port, args.port + 20):
        try:
            server = BridgeServer(store, manager, port=port).start()
            break
        except OSError as exc:
            last_error = exc
            continue
    if server is None:
        print("无法启动本地服务：端口 %d-%d 均被占用（%s）。" % (args.port, args.port + 19, last_error))
        return 1
    url = "http://127.0.0.1:%d/" % server.port
    print("聚合网关 %s 已启动" % __version__)
    print("  控制台：%s" % url)
    print("  API 地址：http://127.0.0.1:%d/v1" % server.port)
    print("  数据目录：%s" % store.root)
    if args.demo:
        print("  演示模式：使用临时数据目录，不读取真实账号。")
    if not args.no_auto_connect:
        server.start_auto_connect()
    # PyInstaller 打包后的程序默认使用原生窗口；源码运行保持浏览器行为。
    # --browser 可用于排查桌面窗口依赖，--no-browser 仍然完全禁止打开界面。
    desktop_mode = (args.desktop or (getattr(sys, "frozen", False) and not args.browser)) and not args.no_browser
    desktop_started = False
    if desktop_mode:
        desktop_started = run_desktop(url, title="聚合网关")
    if desktop_mode and not desktop_started and getattr(sys, "frozen", False):
        # 桌面构建应当保持桌面形态；运行时组件缺失时明确提示，不悄悄跳到浏览器。
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                None,
                "桌面窗口无法启动。请确认 Microsoft Edge WebView2 Runtime 已安装，然后重试。",
                "聚合网关",
                0x10,
            )
        except Exception:
            pass
        server.stop()
        if demo_dir:
            demo_dir.cleanup()
        return 1
    if not desktop_started and not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    if desktop_started:
        # 桌面窗口关闭后直接停止网关。
        server.stop()
        if demo_dir:
            demo_dir.cleanup()
        return 0
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n正在停止…")
    finally:
        server.stop()
        if demo_dir:
            demo_dir.cleanup()
    return 0


if __name__ == "__main__":
    sys.exit(main())
