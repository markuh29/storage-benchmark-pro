# -*- mode: python ; coding: utf-8 -*-
# App bauen:  python3 -m PyInstaller --noconfirm storage-benchmark-pro.spec

a = Analysis(
    ['program.py'],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter'],  # auf dem Mac kommt der Ordnerdialog vom System
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Storage Benchmark Pro Standalone',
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
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='Storage Benchmark Pro Standalone',
)
app = BUNDLE(
    coll,
    name='Storage Benchmark Pro Standalone.app',
    icon='icon.icns',
    bundle_identifier='com.smotographers.storagebenchmark',
    version='2.0',
)
