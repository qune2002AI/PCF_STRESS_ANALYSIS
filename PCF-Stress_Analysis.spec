# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['stress/desktop.py'],
    pathex=['.'],
    binaries=[],
    datas=[('stress/data', 'stress/data'), ('stress/samples/L-bend.pcf', 'samples'), ('stress/samples/HOS-80A.pcf', 'samples'), ('stress/samples/HOR-80A.pcf', 'samples')],
    hiddenimports=['stress.model', 'stress.analysis', 'stress.pipe_tables', 'stress.pcf'],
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
    name='PCF-Stress_Analysis',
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
)
