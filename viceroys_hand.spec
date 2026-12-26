# -*- mode: python ; coding: utf-8 -*-
import os
from PyInstaller.utils.hooks import collect_all

ROOT = os.path.abspath(SPECPATH)

wv_datas, wv_bins, wv_hidden = collect_all("webview")
pn_datas, pn_bins, pn_hidden = collect_all("pythonnet")
cl_datas, cl_bins, cl_hidden = collect_all("clr_loader")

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
] + wv_datas + pn_datas + cl_datas

_live_db = os.path.join(ROOT, "data", "game_db_live.json")
if os.path.exists(_live_db):
    datas.append((_live_db, "data"))

binaries = wv_bins + pn_bins + cl_bins

hiddenimports = [
    "scipy.sparse.csgraph._validation",
    "scipy._lib.messagestream",
] + wv_hidden + pn_hidden + cl_hidden

excludes = [
    "UnityPy",
    "PIL",
    "pytest",
    "tkinter",
    "matplotlib",
    "PySide6",
    "shiboken6",
]

a = Analysis(
    [os.path.join(ROOT, "run_advisor.py")],
    pathex=[ROOT],
    binaries=binaries,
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
