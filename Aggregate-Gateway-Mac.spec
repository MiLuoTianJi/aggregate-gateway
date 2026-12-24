# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 配置：聚合网关 0.3.0 macOS 应用（聚合网关.app）。

构建前请先运行 build_mac.py（会自动生成 app.icns 并调用 PyInstaller）。
"""

from PyInstaller.utils.hooks import collect_submodules

datas = [
    ('app.icns', '.'),
    ('app.ico', '.'),
    ('app-icon.svg', 'bridge/web'),
    ('使用说明.md', '.'),
    ('docs', 'docs'),
    ('LICENSE-WorkBuddy-Shared-Model.txt', '.'),
    ('bridge/web/index.html', 'bridge/web'),
    ('bridge/web/app.css', 'bridge/web'),
    ('bridge/web/app.js', 'bridge/web'),
    ('bridge/web/logos', 'bridge/web/logos'),
]

hiddenimports = collect_submodules('bridge') + collect_submodules('qrcode') + [
    'cryptography',
    'cryptography.hazmat.primitives.ciphers',
    'cryptography.hazmat.primitives.ciphers.algorithms',
    'cryptography.hazmat.primitives.ciphers.modes',
    'yaml',
    'tomlkit',
    'qrcode',
    'qrcode.image.svg',
    'qrcode.image.base',
]

try:
    hiddenimports += collect_submodules('webview')
except Exception:
    pass

# macOS 原生窗口后端 (pywebview -> WKWebView / Cocoa)
for mod in ('webview.platforms.cocoa', 'Foundation', 'AppKit', 'WebKit', 'objc'):
    if mod not in hiddenimports:
        hiddenimports.append(mod)

a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['winreg', 'pythonnet', 'clr_loader'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='Aggregate-Gateway',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['app.icns'],
)

app = BUNDLE(
    exe,
    name='聚合网关.app',
    icon='app.icns',
    bundle_identifier='com.aggregate.gateway',
    info_plist={
        'CFBundleName': '聚合网关',
        'CFBundleDisplayName': '聚合网关',
        'CFBundleShortVersionString': '0.3.0',
        'CFBundleVersion': '0.3.0',
        'NSHighResolutionCapable': True,
        'NSLocalNetworkUsageDescription': '聚合网关需要在本机监听端口以提供统一的模型 API 服务。',
    },
)
