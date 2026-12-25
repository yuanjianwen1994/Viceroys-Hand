"""Native Windows Edge WebView2 Desktop Shell hosting the unified Storm-Forge Web UI."""
from __future__ import annotations

import os
import pathlib
import time
import webbrowser
from typing import Any, Callable

from ats_advisor import __app_name__, __version__
from ats_advisor.config import resource_root, save_user_settings, user_data_dir
from ats_advisor.server import AdvisorStateHub


def format_status_badge(payload: dict[str, Any]) -> tuple[str, bool, bool]:
    """Return (status_text, is_live, is_warning) consistently across Desktop & Web."""
    rep = payload.get("report") or {}
    br = payload.get("bridge") or {}
    src = rep.get("source")
    mode = rep.get("mode")
    if src == "live_bridge":
        txt = "LIVE 500ms 实时直连" if mode == "settlement" else "LIVE 已连接 · 大地图/主菜单"
        return txt, True, False
    if src == "live_menu_preview":
        return "LIVE 已连接 · 主菜单（预览上次未完存档）", True, False
    if src == "save_fallback":
        txt = "SAVE 存档回退模式（插件待重启更新）" if br.get("bridgeOutdated") else "SAVE 存档回退模式（实时连接超时）"
        return txt, False, True
    if src == "save_file":
        return "SAVE 存档自动监听模式", False, False
    return "等待游戏数据...", False, False


def _app_icon_path() -> str | None:
    for name in ("app_icon.ico", "app_icon.png"):
        p = resource_root() / "assets" / name
        if p.exists():
            return str(p)
    return None


class DesktopApi:
    """JS-to-Python bridge exposed as `window.pywebview.api` inside the WebView2 desktop window."""

    def __init__(self, hub: AdvisorStateHub, local_url: str, lan_urls: list[str]) -> None:
        self._hub = hub
        self._local_url = local_url
        self._lan_urls = lan_urls
        self._window: Any = None
        self.on_top: bool = False
        self.compact: bool = False
        self._normal_size: tuple[int, int] = (1320, 860)
        self._saved_on_top: bool = False

    def attach_window(self, window: Any) -> None:
        """Bind native pywebview Window privately (leading underscore prevents js_api reflection recursion)."""
        self._window = window

    def get_desktop_info(self) -> dict[str, Any]:
        return {
            "is_desktop": True,
            "local_url": self._local_url,
            "lan_urls": [f"http://{ip}:{self._hub.config.server_port}" for ip in self._lan_urls],
            "compact": self.compact,
            "on_top": self.on_top,
        }

    def set_on_top(self, enabled: bool) -> dict[str, Any]:
        self.on_top = bool(enabled)
        if self._window is not None:
            try:
                self._window.on_top = self.on_top
            except Exception:
                pass
        return {"ok": True, "on_top": self.on_top}

    def set_compact(self, enabled: bool) -> dict[str, Any]:
        target = bool(enabled)
        if target == self.compact:
            return {"ok": True, "compact": self.compact, "on_top": self.on_top}

        if target:
            self._saved_on_top = self.on_top
            if self._window is not None:
                try:
                    w = int(getattr(self._window, "width", 1320) or 1320)
                    h = int(getattr(self._window, "height", 860) or 860)
                    if w > 520 and h > 420:
                        self._normal_size = (w, h)
                except Exception:
                    pass
                try:
                    self._window.resize(440, 680)
                    self._window.on_top = True
                except Exception:
                    pass
            self.compact = True
            self.on_top = True
        else:
            self.compact = False
            self.on_top = self._saved_on_top
            if self._window is not None:
                try:
                    self._window.on_top = self.on_top
                    self._window.resize(*self._normal_size)
                except Exception:
                    pass
        return {"ok": True, "compact": self.compact, "on_top": self.on_top}

    def choose_game_dir(self) -> dict[str, Any]:
        if self._window is None:
            return {"ok": False, "error": "桌面窗口未就绪"}
        try:
            import webview

            dlg_mode = webview.FileDialog.FOLDER if hasattr(webview, "FileDialog") else 20
            res = self._window.create_file_dialog(
                dlg_mode,
                directory=str(self._hub.config.game_dir),
                allow_multiple=False,
            )
        except Exception as exc:
            return {"ok": False, "error": f"打开目录选择器失败: {exc}"}

        if not res:
            return {"ok": False, "cancelled": True}

        selected = res[0] if isinstance(res, (list, tuple)) else str(res)
        gd = pathlib.Path(str(selected))
        if not (gd / "Against the Storm.exe").exists():
            return {"ok": False, "error": f"该目录下未找到 Against the Storm.exe：\n{gd}"}

        self._hub.config.game_dir = gd
        save_user_settings({"game_dir": str(gd)})
        payload = self._hub.refresh_once()
        return {"ok": True, "gameDir": str(gd), "payload": payload}

    def open_save_dir(self) -> dict[str, Any]:
        sd = self._hub.config.save_dir
        if not sd.exists():
            return {"ok": False, "error": f"存档目录不存在: {sd}"}
        try:
            if hasattr(os, "startfile"):
                os.startfile(str(sd))  # type: ignore[attr-defined]
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def open_external(self, url: str = "") -> dict[str, Any]:
        target = (url or self._local_url).strip()
        if not target.startswith(("http://", "https://")):
            return {"ok": False, "error": "仅允许打开 http:// 或 https:// 链接"}
        webbrowser.open(target)
        return {"ok": True}


def run_desktop_app(
    hub: AdvisorStateHub,
    local_url: str,
    lan_urls: list[str],
    on_quit: Callable[[], None] | None = None,
) -> int:
    """Launch Edge WebView2 native window pointing at local_url, falling back to system browser."""
    storage_dir = user_data_dir() / "webview2"
    try:
        storage_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    os.environ.setdefault("WEBVIEW2_USER_DATA_FOLDER", str(storage_dir))

    try:
        import webview

        api = DesktopApi(hub=hub, local_url=local_url, lan_urls=lan_urls)
        win = webview.create_window(
            title=f"{__app_name__} v{__version__}",
            url=local_url,
            js_api=api,
            width=1320,
            height=860,
            min_size=(400, 360),
            background_color="#090d12",
            text_select=True,
        )
        api.attach_window(win)
        if win is not None and on_quit is not None:
            try:
                win.events.closed += on_quit
            except Exception:
                pass

        start_kwargs: dict[str, Any] = {
            "gui": "edgechromium",
            "private_mode": False,
            "storage_path": str(storage_dir),
        }
        icon = _app_icon_path()
        if icon:
            start_kwargs["icon"] = icon
        webview.start(**start_kwargs)
        return 0
    except Exception as exc:
        print(f"[Desktop] Edge WebView2 启动失败，已自动回退到系统浏览器 ({exc})", flush=True)
        webbrowser.open(local_url)
        try:
            while True:
                time.sleep(1.0)
        except KeyboardInterrupt:
            pass
        return 0
    finally:
        if on_quit is not None:
            try:
                on_quit()
            except Exception:
                pass
