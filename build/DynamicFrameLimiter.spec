# -*- mode: python ; coding: utf-8 -*-
import os
import re


def _version() -> str:
    """The version in dfl/__init__.py, so the exe and the Setup agree.

    Read at build time rather than passed in: the spec is what PyInstaller runs,
    and a release built from this file by hand should carry the same number as
    one built by release.py.
    """
    path = os.path.join(SPECPATH, '..', 'dfl', '__init__.py')
    try:
        with open(path, encoding='utf-8') as handle:
            text = handle.read()
    except OSError:
        return '0.0.0'
    found = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', text)
    return found.group(1) if found else '0.0.0'


def _version_file() -> str:
    """Write the Windows version resource that File Properties reads.

    Without it the portable exe shows no Product version at all, so two builds
    in one folder cannot be told apart without a hash. The Setup gets its number
    from the installer script; this is the same number for the app itself.
    """
    version = _version()
    numbers = [int(part) for part in re.findall(r'\d+', version)[:4]]
    numbers += [0] * (4 - len(numbers))
    quad = ', '.join(str(number) for number in numbers)
    text = f'''VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=({quad}),
    prodvers=({quad}),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable('040904B0', [
        StringStruct('CompanyName', 'Vyathaen'),
        StringStruct('FileDescription', 'Dynamic Frame Limiter'),
        StringStruct('FileVersion', '{version}'),
        StringStruct('InternalName', 'DynamicFrameLimiter'),
        StringStruct('OriginalFilename', 'DynamicFrameLimiter.exe'),
        StringStruct('ProductName', 'Dynamic Frame Limiter'),
        StringStruct('ProductVersion', '{version}')])
      ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
'''
    target = os.path.join(SPECPATH, 'version_info.txt')
    with open(target, 'w', encoding='utf-8', newline='\n') as handle:
        handle.write(text)
    return target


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
    version=_version_file(),
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
