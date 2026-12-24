# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 配置：聚合网关 0.3.0 单文件 Windows 可执行文件。"""

from PyInstaller.utils.hooks import collect_submodules

datas = [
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
    'winreg',
]
try:
    hiddenimports += collect_submodules('webview')
except Exception:
    # 源码打包环境尚未安装 pywebview 时仍允许构建浏览器回退版。
    pass
a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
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
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['app.ico'],
    version='version_info.txt',
)
