# -*- mode: python ; coding: utf-8 -*-
import os


a = Analysis(
    ['../launcher.py'],
    pathex=[],
    binaries=[],
    # The icon file travels with the program: the exe's own icon is set below,
    # but the window and the notification area load it from disk at runtime.
    # That one file and nothing else - assets/ also holds the source artwork the
    # icon is cut from and the 256 px copy, and neither belongs in a build.
    datas=[(os.path.join(SPECPATH, '..', 'assets', 'dfl.ico'), 'assets')],
    hiddenimports=['adlx.ADLX'],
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
    name='DynamicFrameLimiter',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    # Windows does not deliver a hotkey to a process below the integrity level
    # of the window in front, and some games run elevated: ask for administrator
    # so the key works inside them. The login start moves to a logon task (see
    # dfl/autostart.py), which is the only way to start this without a prompt.
    # The level is written into the manifest below, which is also where DPI
    # awareness is declared: Windows applies both before the process starts, so
    # the first window is already drawn at the display's own scale.
    uac_admin=True,
    manifest=os.path.join(SPECPATH, 'app.manifest'),
    icon=os.path.join(SPECPATH, '..', 'assets', 'dfl.ico'),
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
