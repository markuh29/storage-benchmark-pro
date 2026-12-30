# -*- mode: python ; coding: utf-8 -*-
# App bauen:  python3 -m PyInstaller --noconfirm storage-benchmark-pro.spec
# Für Apple Silicon und Intel zugleich (braucht Python von python.org):  TARGET_ARCH=universal2 davor setzen

import os
import sys
import sysconfig

NAME = 'Storage Benchmark Pro'
VERSION = '2.0'
python_license = os.path.join(sys.base_prefix if sys.platform == 'win32' else sysconfig.get_path('stdlib'), 'LICENSE.txt')


def windows_version():
    """Angaben unter Eigenschaften → Details"""
    if sys.platform != 'win32':
        return None
    from PyInstaller.utils.win32 import versioninfo as v
    numbers = tuple(int(n) for n in (VERSION + '.0.0.0').split('.')[:4])
    texts = {'ProductName': NAME, 'FileDescription': NAME, 'ProductVersion': VERSION, 'FileVersion': VERSION, 'CompanyName': 'Smotographers', 'LegalCopyright': 'Copyright (c) 2026 Smotographers, MIT License'}
    return v.VSVersionInfo(
        ffi=v.FixedFileInfo(filevers=numbers, prodvers=numbers),
        kids=[v.StringFileInfo([v.StringTable('040704B0', [v.StringStruct(k, t) for k, t in texts.items()])]), v.VarFileInfo([v.VarStruct('Translation', [0x0407, 1200])])],
    )


a = Analysis(
    ['program.py'],
    datas=[('LICENSE', '.')] + ([(python_license, 'python-lizenz')] if os.path.exists(python_license) else []),
    excludes=['tkinter'] if sys.platform == 'darwin' else [],  # auf dem Mac kommt der Ordnerdialog vom System
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    console=False,
    icon='icon.ico' if sys.platform == 'win32' else None,
    version=windows_version(),
    upx=False,
    target_arch=os.environ.get('TARGET_ARCH'),
)
coll = COLLECT(exe, a.binaries, a.datas, name=NAME, upx=False)
app = BUNDLE(
    coll,
    name=NAME + '.app',
    icon='icon.icns',
    bundle_identifier='com.smotographers.storagebenchmark',
    version=VERSION,
    info_plist={
        'CFBundleDevelopmentRegion': 'de',
        'LSMinimumSystemVersion': '11.0',
        'LSUIElement': True,  # Bedienung läuft im Browser, darum kein Symbol im Dock
        'NSRemovableVolumesUsageDescription': 'Zum Testen schreibt das Programm Testdateien auf das gewählte Laufwerk und löscht sie danach.',
        'NSNetworkVolumesUsageDescription': 'Zum Testen schreibt das Programm Testdateien auf das gewählte Laufwerk und löscht sie danach.',
    },
)
