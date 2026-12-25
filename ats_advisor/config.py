"""Configuration, frozen-resource resolution, and Steam/save auto-detection."""
from __future__ import annotations

import json
import os
import pathlib
import re
import socket
import sys
from dataclasses import dataclass, field
from typing import Any


def resource_root() -> pathlib.Path:
    """Return bundle root (PyInstaller _MEIPASS when frozen, repo root otherwise)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return pathlib.Path(sys._MEIPASS)
    return pathlib.Path(__file__).resolve().parent.parent


def user_data_dir() -> pathlib.Path:
    """Return writable per-user data directory for settings and cached live DB."""
    if getattr(sys, "frozen", False):
        base = pathlib.Path(os.environ.get("LOCALAPPDATA") or pathlib.Path.home())
        return base / "ViceroysHand"
    return resource_root() / "data"


ROOT_DIR = resource_root()
DATA_DIR = ROOT_DIR / "data"
BRIDGE_DIR = ROOT_DIR / "bridge"


def _steam_library_game_dirs() -> list[pathlib.Path]:
    """Read Steam install path and libraryfolders.vdf to locate Against the Storm."""
    steam_roots: list[pathlib.Path] = []
    try:
        import winreg  # type: ignore

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            val, _ = winreg.QueryValueEx(key, "SteamPath")
            if val:
                steam_roots.append(pathlib.Path(val))
    except Exception:
        pass
    for default_root in (
        pathlib.Path(r"C:\Program Files (x86)\Steam"),
        pathlib.Path(r"C:\Program Files\Steam"),
    ):
        if default_root not in steam_roots:
            steam_roots.append(default_root)

    candidates: list[pathlib.Path] = []
    for root in steam_roots:
        vdf = root / "steamapps" / "libraryfolders.vdf"
        lib_paths = [root]
        if vdf.exists():
            try:
                text = vdf.read_text(encoding="utf-8", errors="ignore")
                for m in re.finditer(r'"path"\s+"([^"]+)"', text):
                    p = pathlib.Path(m.group(1).replace("\\\\", "\\"))
                    if p not in lib_paths:
                        lib_paths.append(p)
            except Exception:
                pass
        for lib in lib_paths:
            cand = lib / "steamapps" / "common" / "Against the Storm"
            if cand not in candidates:
                candidates.append(cand)
    return candidates


def detect_game_dir() -> pathlib.Path:
    candidates = _steam_library_game_dirs() + [
        pathlib.Path(r"D:\SteamLibrary\steamapps\common\Against the Storm"),
        pathlib.Path(r"D:\Program Files (x86)\Steam\steamapps\common\Against the Storm"),
        pathlib.Path(r"E:\SteamLibrary\steamapps\common\Against the Storm"),
    ]
    for p in candidates:
        if (p / "Against the Storm.exe").exists():
            return p
    return candidates[0]


def detect_save_dir() -> pathlib.Path:
    profile = os.environ.get("USERPROFILE") or str(pathlib.Path.home())
    return pathlib.Path(profile) / "AppData" / "LocalLow" / "Eremite Games" / "Against the Storm"


def detect_lan_ips() -> list[str]:
    """Return sorted non-loopback IPv4 addresses for LAN second-screen access."""
    ips: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            primary = s.getsockname()[0]
            if primary and not primary.startswith(("127.", "169.254.")):
                ips.append(primary)
    except Exception:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip and not ip.startswith(("127.", "169.254.")) and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    return ips


def settings_file_path() -> pathlib.Path:
    return user_data_dir() / "settings.json"


def load_user_settings() -> dict[str, Any]:
    path = settings_file_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_user_settings(updates: dict[str, Any]) -> None:
    path = settings_file_path()
    try:
        current = load_user_settings()
        current.update({k: v for k, v in updates.items() if v is not None})
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


@dataclass
class AdvisorConfig:
    game_dir: pathlib.Path = field(default_factory=detect_game_dir)
    save_dir: pathlib.Path = field(default_factory=detect_save_dir)
    live_bridge_url: str = "http://127.0.0.1:27182"
    server_host: str = "0.0.0.0"
    server_port: int = 8765
    llm_url: str = field(default_factory=lambda: os.environ.get("ATS_LLM_URL", "http://127.0.0.1:1234/v1"))
    llm_model: str = field(default_factory=lambda: os.environ.get("ATS_LLM_MODEL", "google/gemma-4-e4b"))
    fair_play_mode: bool = True
    lang: str = "bilingual"  # "zh" | "en" | "bilingual"
    horizon_sec: float = 600.0

    @classmethod
    def from_user_settings(cls, **overrides: Any) -> "AdvisorConfig":
        saved = load_user_settings()
        kwargs: dict[str, Any] = {}
        if saved.get("game_dir"):
            gd = pathlib.Path(str(saved["game_dir"]))
            if gd.exists():
                kwargs["game_dir"] = gd
        if "fair_play_mode" in saved:
            kwargs["fair_play_mode"] = bool(saved["fair_play_mode"])
        if isinstance(saved.get("server_port"), int) and 1 <= saved["server_port"] <= 65535:
            kwargs["server_port"] = saved["server_port"]
        if saved.get("llm_url"):
            kwargs["llm_url"] = str(saved["llm_url"])
        if saved.get("llm_model"):
            kwargs["llm_model"] = str(saved["llm_model"])
        for k, v in overrides.items():
            if v is not None:
                kwargs[k] = v
        return cls(**kwargs)
