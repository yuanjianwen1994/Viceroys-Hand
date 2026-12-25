# -*- mode: python ; coding: utf-8 -*-
import os

ROOT = os.path.abspath(SPECPATH)

datas = [
    (os.path.join(ROOT, "data", "game_db.json"), "data"),
    (os.path.join(ROOT, "data", "loca_zh_en.json"), "data"),
    (os.path.join(ROOT, "ats_advisor", "web", "index.html"), os.path.join("ats_advisor", "web")),
    (os.path.join(ROOT, "bridge", "AtsLiveBridge.dll"), "bridge"),
    (
        os.path.join(ROOT, "bridge", "vendor", "doorstop_4.6.0", "x64", "winhttp.dll"),
        os.path.join("bridge", "vendor", "doorstop_4.6.0", "x64"),
    ),
    (os.path.join(ROOT, "assets", "app_icon.ico"), "assets"),
    (os.path.join(ROOT, "assets", "app_icon.png"), "assets"),
]

hiddenimports = [
    "scipy.optimize._highs._highs_wrapper",
    "scipy.optimize._highs._highs_constants",
    "scipy.sparse.csgraph._validation",
    "scipy._lib.messagestream",
    "PySide6.QtSvg",
]

excludes = [
    "UnityPy",
    "PIL",
    "pytest",
    "tkinter",
    "matplotlib",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtMultimedia",
    "PySide6.QtSql",
    "PySide6.QtPdf",
    "PySide6.QtTest",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtPositioning",
    "PySide6.QtPrintSupport",
    "PySide6.QtDBus",
]

a = Analysis(
    [os.path.join(ROOT, "run_advisor.py")],
    pathex=[ROOT],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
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
    name="风暴之城-总督之手",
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
    icon=os.path.join(ROOT, "assets", "app_icon.ico"),
)
