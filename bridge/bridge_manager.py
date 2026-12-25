"""Safe installer/uninstaller and status checker for UnityDoorstop + AtsLiveBridge."""
from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import sys
import urllib.request
from typing import Any


def _bridge_dir() -> pathlib.Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return pathlib.Path(sys._MEIPASS) / "bridge"
    return pathlib.Path(__file__).resolve().parent


BRIDGE_DIR = _bridge_dir()
DOORSTOP_WINHTTP = BRIDGE_DIR / "vendor" / "doorstop_4.6.0" / "x64" / "winhttp.dll"
BRIDGE_DLL = BRIDGE_DIR / "AtsLiveBridge.dll"
MANIFEST_NAME = ".ats_advisor_manifest.json"
EXPECTED_BRIDGE_VERSION = "1.1.1"


def is_game_running() -> bool:
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", "IMAGENAME eq Against the Storm.exe"],
            stderr=subprocess.DEVNULL,
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return b"Against the Storm.exe" in out
    except Exception:
        return False


def check_live_health(endpoint: str = "http://127.0.0.1:27182", timeout: float = 0.35) -> dict[str, Any] | None:
    try:
        req = urllib.request.Request(f"{endpoint}/api/health")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    return None


def get_bridge_status(game_dir: str | pathlib.Path, endpoint: str = "http://127.0.0.1:27182") -> dict[str, Any]:
    gd = pathlib.Path(game_dir)
    manifest_path = gd / MANIFEST_NAME
    winhttp = gd / "winhttp.dll"
    doorstop_ini = gd / "doorstop_config.ini"
    bepinex_dir = gd / "BepInEx"
    bridge_sub_dll = gd / "AtsAdvisorBridge" / "AtsLiveBridge.dll"

    installed_by_us = manifest_path.exists() and bridge_sub_dll.exists() and winhttp.exists()
    health = check_live_health(endpoint)
    bridge_ver = health.get("bridgeVersion", "") if health else ""
    bridge_err = health.get("lastError", "") if health else ""
    outdated = bool(health and bridge_ver != EXPECTED_BRIDGE_VERSION)
    if installed_by_us and not outdated and manifest_path.exists():
        try:
            mf = json.loads(manifest_path.read_text(encoding="utf-8"))
            if mf.get("bridgeVersion") != EXPECTED_BRIDGE_VERSION:
                outdated = True
        except Exception:
            pass
    return {
        "gameDir": str(gd),
        "gameDirExists": gd.exists(),
        "bridgeDllBuilt": BRIDGE_DLL.exists(),
        "doorstopAvailable": DOORSTOP_WINHTTP.exists(),
        "installed": installed_by_us,
        "expectedVersion": EXPECTED_BRIDGE_VERSION,
        "bridgeOutdated": outdated,
        "bridgeLastError": bridge_err,
        "hasThirdPartyWinhttp": winhttp.exists() and not manifest_path.exists(),
        "bepinexDetected": bepinex_dir.exists(),
        "doorstopIniExists": doorstop_ini.exists(),
        "gameRunning": is_game_running(),
        "liveReachable": health is not None,
        "liveHealth": health,
    }


def install_bridge(game_dir: str | pathlib.Path) -> dict[str, Any]:
    gd = pathlib.Path(game_dir)
    if not gd.exists():
        return {"ok": False, "error": f"游戏目录不存在: {gd}"}
    if not BRIDGE_DLL.exists():
        return {"ok": False, "error": f"未找到已编译的 AtsLiveBridge.dll: {BRIDGE_DLL}"}
    if not DOORSTOP_WINHTTP.exists():
        return {"ok": False, "error": f"未找到 UnityDoorstop winhttp.dll: {DOORSTOP_WINHTTP}"}
    if is_game_running():
        return {"ok": False, "error": "检测到《风暴之城》正在运行，请先关闭游戏再安装/更新实时读取插件。"}

    manifest_path = gd / MANIFEST_NAME
    winhttp_dst = gd / "winhttp.dll"
    ini_dst = gd / "doorstop_config.ini"

    if (gd / "BepInEx").exists() or (winhttp_dst.exists() and not manifest_path.exists()):
        return {
            "ok": False,
            "error": "检测到已有 BepInEx 或第三方 winhttp.dll，为避免冲突已中止自动覆盖。请手动将 AtsLiveBridge.dll 作为插件加载。",
        }

    sub_dir = gd / "AtsAdvisorBridge"
    sub_dir.mkdir(parents=True, exist_ok=True)
    dll_dst = sub_dir / "AtsLiveBridge.dll"

    shutil.copy2(DOORSTOP_WINHTTP, winhttp_dst)
    shutil.copy2(BRIDGE_DLL, dll_dst)

    ini_content = (
        "# 风暴之城-总督之手 (Viceroy's Hand) Read-Only Live Telemetry Bridge (UnityDoorstop v4)\n"
        "[General]\n"
        "enabled=true\n"
        "target_assembly=AtsAdvisorBridge\\AtsLiveBridge.dll\n"
        "redirect_output_log=false\n"
        "boot_config_override=\n"
        "ignore_disable_switch=false\n\n"
        "[UnityMono]\n"
        "dll_search_path_override=\n"
        "debug_enabled=false\n"
        "debug_address=127.0.0.1:10000\n"
        "debug_suspend=false\n\n"
        "[Il2Cpp]\n"
        "coreclr_path=\n"
        "corlib_dir=\n"
    )
    ini_dst.write_text(ini_content, encoding="utf-8")

    manifest = {
        "files": [
            "winhttp.dll",
            "doorstop_config.ini",
            "AtsAdvisorBridge/AtsLiveBridge.dll",
            "AtsAdvisorBridge/bridge.log",
        ],
        "dirs": ["AtsAdvisorBridge"],
        "bridgeVersion": EXPECTED_BRIDGE_VERSION,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return {
        "ok": True,
        "message": "实时读取插件已安装！现在启动《风暴之城》，助手将自动进入 LIVE 500ms 实时模式。",
        "status": get_bridge_status(gd),
    }


def uninstall_bridge(game_dir: str | pathlib.Path) -> dict[str, Any]:
    gd = pathlib.Path(game_dir)
    if is_game_running():
        return {"ok": False, "error": "检测到《风暴之城》正在运行，请先关闭游戏再卸载插件。"}
    manifest_path = gd / MANIFEST_NAME
    if not manifest_path.exists():
        return {"ok": False, "error": "未检测到本工具安装的实时插件清单 (.ats_advisor_manifest.json)。"}

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    removed: list[str] = []
    for rel in manifest.get("files", []):
        p = gd / rel
        if p.exists() and p.is_file():
            p.unlink()
            removed.append(rel)
    for rel_dir in manifest.get("dirs", []):
        d = gd / rel_dir
        if d.exists() and d.is_dir():
            try:
                d.rmdir()
            except OSError:
                pass
    manifest_path.unlink(missing_ok=True)
    return {
        "ok": True,
        "message": "已干净卸载实时读取插件，游戏目录已恢复原状。",
        "removed": removed,
        "status": get_bridge_status(gd),
    }
