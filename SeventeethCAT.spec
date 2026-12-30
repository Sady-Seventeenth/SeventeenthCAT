# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

block_cipher = None

_asset_datas = [
    (str(p), str(Path("assets") / p.relative_to("assets").parent))
    for p in Path("assets").rglob("*")
    if p.is_file()
]

a = Analysis(
    ['main.py'],
    pathex=['.'],
    binaries=[(str(Path(SPECPATH) / 'cat_audio_core.pyd'), '.')] if (Path(SPECPATH) / 'cat_audio_core.pyd').is_file() else [],
    datas=_asset_datas,
    hiddenimports=[
        'qrcode',
        'yandex_music',
        'yandex_music.device_auth',
        'yt_dlp',
        'requests',
        'PIL',
        'colorsys',
        'winreg',
        'sqlite3',
        'fontTools',
        'PyQt6.QtNetwork',
        'PyQt6.QtMultimedia',
        'winrt',
        'winrt._winrt',
        'winrt.runtime',
        'winrt.windows.foundation',
        'winrt.windows.foundation.collections',
        'winrt.windows.media',
        'winrt.windows.media.interop',
        'winrt.windows.storage',
        'winrt.windows.storage.streams',
        'core.recommendation_engine',
        'core.sc_auth_server',
        'core.sync_manager',
        'core.version',
        'core.remote_server',
        'core.memory_optimizer',
        'core.updater',
        'gui.soundcloud_login_dialog',
        'gui.sync_dialog',
        'gui.remote_dialog',
        'gui.update_dialog',
        'gui.playlist_cover',
        'gui.playlist_settings',
        'packaging',
        'psutil',
    ],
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
    [],
    exclude_binaries=True,
    name='SeventeethCAT',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='assets/icon.ico',
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=['cat_audio_core.pyd'],
    name='SeventeethCAT',
)
