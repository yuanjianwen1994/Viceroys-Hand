"""Local HTTP + SSE server for 风暴之城-总督之手 (Viceroy's Hand) Web Dashboard & Desktop UI."""
from __future__ import annotations

import copy
import json
import os
import pathlib
import sys
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from ats_advisor.advisor import AdvisorEngine
from ats_advisor.config import AdvisorConfig, detect_lan_ips, resource_root, save_user_settings
from ats_advisor.game_db import GameDB
from ats_advisor.icons import get_icon, has_cached_game_icons
from ats_advisor.local_llm import ask_local_strategist
from ats_advisor.models import AdvisorReport, BuildingInstance, SettlementSnapshot
from ats_advisor.telemetry import TelemetryManager
from bridge.bridge_manager import get_bridge_status, install_bridge, uninstall_bridge

WEB_DIR = resource_root() / "ats_advisor" / "web"


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that ignores expected client-disconnect socket errors."""

    allow_reuse_address = True
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, TimeoutError)):
            return
        if isinstance(exc, OSError) and getattr(exc, "winerror", None) in (10053, 10054, 10058):
            return
        super().handle_error(request, client_address)


class AdvisorStateHub:
    """Thread-safe polling loop holding the latest snapshot, report, and bridge status."""

    def __init__(self, config: AdvisorConfig) -> None:
        self.config = config
        self.db = GameDB()
        self.telemetry = TelemetryManager(config, self.db)
        self.engine = AdvisorEngine(self.db)
        self._lock = threading.Lock()
        self._latest_snap: SettlementSnapshot | None = None
        self._latest_report: AdvisorReport | None = None
        self._latest_bridge: dict[str, Any] = get_bridge_status(config.game_dir, config.live_bridge_url)
        self._version = 0
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def refresh_once(self) -> dict[str, Any]:
        snap = self.telemetry.poll()
        bridge_st = get_bridge_status(self.config.game_dir, self.config.live_bridge_url)
        if snap is not None:
            rep = self.engine.analyze(snap)
        else:
            rep = AdvisorReport(
                source="none",
                mode="waiting",
                timestamp_ms=int(time.time() * 1000),
                summary={"status": "未检测到存档或运行中的《风暴之城》实例"},
            )
        with self._lock:
            self._latest_snap = snap
            self._latest_report = rep
            self._latest_bridge = bridge_st
            self._version += 1
        return self.get_payload()

    def get_payload(self) -> dict[str, Any]:
        with self._lock:
            rep = self._latest_report.to_dict() if self._latest_report else {}
            return {
                "version": self._version,
                "report": rep,
                "bridge": self._latest_bridge,
                "settings": {
                    "fair_play_mode": self.config.fair_play_mode,
                    "lang": self.config.lang,
                    "game_dir": str(self.config.game_dir),
                    "save_dir": str(self.config.save_dir),
                    "server_host": self.config.server_host,
                    "lan_urls": [f"http://{ip}:{self.config.server_port}" for ip in detect_lan_ips()],
                    "has_cached_game_icons": has_cached_game_icons(),
                    "llm_url": self.config.llm_url,
                    "llm_model": self.config.llm_model,
                },
            }

    def start_background(self, interval_sec: float = 0.7) -> None:
        if self._thread and self._thread.is_alive():
            return
        self.refresh_once()

        def _loop() -> None:
            while not self._stop_event.wait(interval_sec):
                try:
                    self.refresh_once()
                except Exception as exc:
                    if os.environ.get("ATS_DEBUG"):
                        print(f"[Poller] refresh_once error: {exc}", file=sys.stderr)

        self._thread = threading.Thread(target=_loop, daemon=True, name="AtsAdvisorPoller")
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def simulate_what_if(self, params: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            snap = copy.deepcopy(self._latest_snap)
        if snap is None or snap.mode != "settlement":
            return {"ok": False, "error": "仅在定居点局内状态可用沙盒推演。"}

        wc_delta = int(params.get("woodcutters_delta", 0))
        if wc_delta != 0:
            per_wc = max(1, int(round(snap.hostility.points_per_woodcutter * snap.hostility.multiplier)))
            snap.hostility.points = max(0, snap.hostility.points + wc_delta * per_wc)
            snap.hostility.level = snap.hostility.points // 100
        host_delta = int(params.get("hostility_delta", 0))
        if host_delta != 0:
            snap.hostility.points = max(0, snap.hostility.points + host_delta)
            snap.hostility.level = snap.hostility.points // 100
        if "favor_race" in params:
            snap.favorite_race = params["favor_race"] or None
        add_b = params.get("add_building")
        if add_b:
            binfo = self.db.get_building(str(add_b))
            if binfo:
                snap.buildings.append(BuildingInstance(
                    id=99999,
                    model=str(add_b),
                    category="workshop" if binfo.get("type") == "Workshop" else "institution",
                    workplaces=int(binfo.get("workplaces", 2)),
                ))
        snap.source = "simulation"
        rep = self.engine.analyze(snap)
        return {"ok": True, "report": rep.to_dict()}


def create_server(hub: AdvisorStateHub) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return  # quiet HTTP logs

        def _send_json(self, code: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
            except (ConnectionError, OSError):
                return

        def _is_loopback(self) -> bool:
            ip = self.client_address[0] if self.client_address else ""
            return ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8")
            return json.loads(raw) if raw.strip() else {}

        def do_GET(self) -> None:
            path = self.path.split("?")[0]
            if path == "/" or path == "/index.html":
                html_path = WEB_DIR / "index.html"
                body = html_path.read_bytes()
                try:
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    self.wfile.flush()
                except (ConnectionError, OSError):
                    return
                return
            if path == "/api/report":
                self._send_json(HTTPStatus.OK, hub.get_payload())
                return
            if path.startswith("/api/icon/"):
                rel = path[len("/api/icon/"):]
                parts = rel.split("/", 1)
                if len(parts) == 2 and parts[0] and parts[1]:
                    kind = urllib.parse.unquote(parts[0])
                    raw_id = parts[1][:-4] if parts[1].endswith(".png") else parts[1]
                    item_id = urllib.parse.unquote(raw_id)
                    data, ctype, source = get_icon(kind, item_id, live_bridge_url=hub.config.live_bridge_url)
                    cache_hdr = "public, max-age=86400" if source.startswith("game_") else "no-cache"
                    try:
                        self.send_response(HTTPStatus.OK)
                        self.send_header("Content-Type", ctype)
                        self.send_header("Content-Length", str(len(data)))
                        self.send_header("X-Icon-Source", source)
                        self.send_header("Cache-Control", cache_hdr)
                        self.end_headers()
                        self.wfile.write(data)
                        self.wfile.flush()
                    except (ConnectionError, OSError):
                        return
                    return
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "invalid_icon_path"})
                return
            if path == "/api/stream":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                last_v = -1
                try:
                    while not hub._stop_event.is_set():
                        pl = hub.get_payload()
                        if pl["version"] != last_v:
                            last_v = pl["version"]
                            msg = f"data: {json.dumps(pl, ensure_ascii=False)}\n\n".encode("utf-8")
                            self.wfile.write(msg)
                            self.wfile.flush()
                        time.sleep(0.5)
                except Exception as exc:
                    if os.environ.get("ATS_DEBUG"):
                        print(f"[Poller] refresh_once error: {exc}", file=sys.stderr)
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

        def do_POST(self) -> None:
            path = self.path.split("?")[0]
            body = self._read_json_body()
            if path == "/api/settings":
                if "fair_play_mode" in body:
                    hub.config.fair_play_mode = bool(body["fair_play_mode"])
                    hub.telemetry._last_save_sig = None
                    save_user_settings({"fair_play_mode": hub.config.fair_play_mode})
                if "lang" in body:
                    hub.config.lang = str(body["lang"])
                self._send_json(HTTPStatus.OK, hub.refresh_once())
                return
            if path == "/api/game_dir":
                if not self._is_loopback():
                    self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "出于安全限制，修改游戏目录仅允许在本机 (127.0.0.1) 操作。"})
                    return
                new_dir = pathlib.Path(str(body.get("game_dir") or "").strip())
                if not new_dir.exists():
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"目录不存在: {new_dir}"})
                    return
                hub.config.game_dir = new_dir
                save_user_settings({"game_dir": str(new_dir)})
                self._send_json(HTTPStatus.OK, {"ok": True, "gameDir": str(new_dir), "payload": hub.refresh_once()})
                return
            if path == "/api/llm_settings":
                if not self._is_loopback():
                    self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "出于安全限制，修改 AI 接口仅允许在本机 (127.0.0.1) 操作。"})
                    return
                llm_url = str(body.get("llm_url") or "").strip() or "http://127.0.0.1:1234/v1"
                llm_model = str(body.get("llm_model") or "").strip() or "google/gemma-4-e4b"
                hub.config.llm_url = llm_url
                hub.config.llm_model = llm_model
                save_user_settings({"llm_url": llm_url, "llm_model": llm_model})
                self._send_json(HTTPStatus.OK, {"ok": True, "payload": hub.refresh_once()})
                return
            if path == "/api/open_save_dir":
                if not self._is_loopback():
                    self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "仅允许在本机打开存档目录。"})
                    return
                sd = hub.config.save_dir
                if not sd.exists():
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"目录不存在: {sd}"})
                    return
                try:
                    if hasattr(os, "startfile"):
                        os.startfile(str(sd))  # type: ignore[attr-defined]
                    self._send_json(HTTPStatus.OK, {"ok": True})
                except Exception as exc:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return
            if path == "/api/bridge/install":
                if not self._is_loopback():
                    self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "出于安全限制，插件安装/卸载仅允许在本机 (127.0.0.1) 操作。"})
                    return
                res = install_bridge(hub.config.game_dir)
                hub.refresh_once()
                self._send_json(HTTPStatus.OK, res)
                return
            if path == "/api/bridge/uninstall":
                if not self._is_loopback():
                    self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "出于安全限制，插件安装/卸载仅允许在本机 (127.0.0.1) 操作。"})
                    return
                res = uninstall_bridge(hub.config.game_dir)
                hub.refresh_once()
                self._send_json(HTTPStatus.OK, res)
                return
            if path == "/api/simulate":
                self._send_json(HTTPStatus.OK, hub.simulate_what_if(body))
                return
            if path == "/api/ask":
                q = str(body.get("question", "")).strip()
                if not q:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "请输入问题"})
                    return
                with hub._lock:
                    rep = hub._latest_report
                ans = ask_local_strategist(q, rep, hub.config)
                self._send_json(HTTPStatus.OK, ans)
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    return QuietThreadingHTTPServer((hub.config.server_host, hub.config.server_port), Handler)


def start_http_server_with_port_fallback(
    hub: AdvisorStateHub, max_tries: int = 10
) -> tuple[QuietThreadingHTTPServer, int]:
    """Bind HTTP server on preferred port or increment cleanly if occupied."""
    base_port = int(hub.config.server_port)
    last_err: OSError | None = None
    for offset in range(max_tries):
        cand = base_port + offset
        if cand > 65535:
            break
        hub.config.server_port = cand
        try:
            srv = create_server(hub)
            actual_port = int(srv.server_address[1])
            hub.config.server_port = actual_port
            return srv, actual_port
        except OSError as exc:
            last_err = exc
            continue
    hub.config.server_port = base_port
    if last_err is not None:
        raise last_err
    raise OSError(f"Unable to bind server starting at port {base_port}")
