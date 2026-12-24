"""桌面窗口启动器。

桌面版使用 pywebview 承载本地控制台页面。网关本身仍由 BridgeServer
提供 HTTP API，因此桌面窗口和外部客户端共用同一套地址与鉴权逻辑。
"""
from __future__ import annotations


def _icon_path() -> str:
    """Locate app.ico both in a source checkout and inside a PyInstaller bundle."""
    import sys
    from pathlib import Path

    bundle = getattr(sys, "_MEIPASS", "")
    if bundle:
        candidates = [Path(bundle) / "app.ico"]
    else:
        candidates = [Path(__file__).resolve().parents[1] / "app.ico"]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return ""


def run(url: str, title: str = "聚合网关") -> bool:
    """在原生窗口中打开控制台，返回是否成功启动桌面窗口。"""
    try:
        import webview
    except ImportError:
        return False

    try:
        webview.create_window(
            title,
            url,
            width=1440,
            height=920,
            min_size=(1080, 680),
            resizable=True,
            text_select=True,
        )
        # pywebview 6.x 在 start() 上接收窗口图标；图标随 PyInstaller 一起打包。
        icon = _icon_path()
        options = {"private_mode": False}
        if icon:
            options["icon"] = icon
        # pywebview 的 start() 会阻塞到窗口关闭，正好对应网关的生命周期。
        webview.start(**options)
        return True
    except Exception:
        # 系统没有可用 WebView2/GUI 后端时交给调用方回退到浏览器。
        return False

