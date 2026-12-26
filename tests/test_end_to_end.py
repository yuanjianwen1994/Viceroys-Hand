"""End-to-end integration tests: real Save.save/MetaSave.save, HTTP API, Bridge DLL, Telemetry, & Qt UI."""
from __future__ import annotations

import copy
import json
import os
import pathlib
import shutil
import threading
import urllib.request

from ats_advisor.advisor import AdvisorEngine
from ats_advisor.config import BRIDGE_DIR, AdvisorConfig, detect_lan_ips
from ats_advisor.game_db import GameDB
from ats_advisor.server import AdvisorStateHub, QuietThreadingHTTPServer, create_server
from ats_advisor.telemetry import TelemetryManager
from bridge.bridge_manager import EXPECTED_BRIDGE_VERSION, get_bridge_status, install_bridge, uninstall_bridge


def test_real_saves_end_to_end() -> None:
    save_dir = pathlib.Path(os.environ.get("USERPROFILE", "")) / r"AppData\LocalLow\Eremite Games\Against the Storm"
    if not (save_dir / "Save.save").exists():
        return
    cfg = AdvisorConfig()
    db = GameDB()
    snap = TelemetryManager(cfg, db).poll()
    assert snap is not None
    rep = AdvisorEngine(db).analyze(snap)
    assert rep.diagnostics["elapsed_ms"] < 250.0
    if snap.mode == "settlement":
        assert rep.workforce_plan["success"] is True
        assert len(rep.workforce_plan["assignments"]) > 0
        assert any(d.category == "blueprint" for d in rep.decisions)
    else:
        assert snap.mode == "world_or_menu"
        assert any(d.category == "embarkation" for d in rep.decisions)
        assert any(d.category == "capital_upgrades" for d in rep.decisions)


def test_http_server_and_simulate_endpoints() -> None:
    default_cfg = AdvisorConfig()
    assert default_cfg.server_host == "0.0.0.0"
    assert isinstance(detect_lan_ips(), list)

    cfg = AdvisorConfig(server_host="0.0.0.0", server_port=18765)
    hub = AdvisorStateHub(cfg)
    hub.refresh_once()
    srv = create_server(hub)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen("http://127.0.0.1:18765/", timeout=3) as r:
            assert r.status == 200
            html = r.read().decode("utf-8")
            assert "风暴之城-总督之手" in html

        with urllib.request.urlopen("http://127.0.0.1:18765/api/report", timeout=3) as r:
            assert r.status == 200
            data = json.loads(r.read().decode("utf-8"))
            assert "report" in data and "bridge" in data
            assert data["settings"]["server_host"] == "0.0.0.0"

        req = urllib.request.Request(
            "http://127.0.0.1:18765/api/simulate",
            data=json.dumps({"woodcutters_delta": -2, "hostility_delta": 50}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3) as r:
            assert r.status == 200
            sim = json.loads(r.read().decode("utf-8"))
            if data["report"].get("mode") == "settlement":
                assert sim["ok"] is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_bridge_dll_and_mock_install_uninstall(tmp_path: pathlib.Path, monkeypatch) -> None:
    monkeypatch.setattr("bridge.bridge_manager.is_game_running", lambda: False)
    dll_path = BRIDGE_DIR / "AtsLiveBridge.dll"
    assert dll_path.exists()
    raw = dll_path.read_bytes()
    assert raw[:2] == b"MZ"

    mock_game = tmp_path / "Against the Storm"
    mock_game.mkdir()
    (mock_game / "Against the Storm.exe").write_bytes(b"MZ")

    st0 = get_bridge_status(mock_game)
    assert st0["installed"] is False

    res_in = install_bridge(mock_game)
    assert res_in["ok"] is True
    assert (mock_game / "winhttp.dll").exists()
    assert (mock_game / "doorstop_config.ini").exists()
    assert (mock_game / "AtsAdvisorBridge" / "AtsLiveBridge.dll").exists()

    st1 = get_bridge_status(mock_game)
    assert st1["installed"] is True

    res_out = uninstall_bridge(mock_game)
    assert res_out["ok"] is True
    assert not (mock_game / "winhttp.dll").exists()
    assert not (mock_game / "doorstop_config.ini").exists()
    assert not (mock_game / "AtsAdvisorBridge").exists()

    # Test BepInEx collision guard
    (mock_game / "BepInEx").mkdir()
    res_block = install_bridge(mock_game)
    assert res_block["ok"] is False
    shutil.rmtree(mock_game)


def _write_minimal_unfinished_save(save_dir: pathlib.Path) -> float:
    save_obj = {
        "version": "1.11.5R",
        "conditions": {"biomeName": "Royal Woodlands", "difficulty": "1 Hard", "reputationToWin": 14},
        "gameplay": {"year": 2, "season": 0},
        "gameObjectives": {"finished": False, "hasWon": False, "hasLost": False, "reputation": 2.0, "reputationPenalty": 1.0},
        "engine": {"time": 120.0},
        "hostility": {"points": 50, "level": 0},
        "goods": {"goods": {"goods": [{"Key": "[Mat Raw] Wood", "Value": 30}]}},
        "actors": {"races": ["Human"], "species": {"Human": {"population": 6, "idle": 6, "currentResolve": 15.0, "targetResolve": 15.0}}},
        "buildings": {"buildings": []},
        "orders": {"orders": []},
        "world": {"glades": []},
    }
    sp = save_dir / "Save.save"
    sp.write_text(json.dumps(save_obj), encoding="utf-8")
    return sp.stat().st_mtime


def test_stale_bridge_falls_back_to_active_save(tmp_path: pathlib.Path, monkeypatch) -> None:
    from http.server import BaseHTTPRequestHandler, HTTPServer

    mtime = _write_minimal_unfinished_save(tmp_path)
    monkeypatch.setattr("ats_advisor.telemetry.time.time", lambda: mtime + 60.0)

    class MockBrokenBridge(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/api/health":
                body = b'{"ok":true,"bridgeVersion":"1.0.0","lastError":"KeyNotFoundException"}'
            elif self.path == "/api/state":
                body = b'{"mode":"world_or_menu","timestamp":123}'
            else:
                body = b'{"ready":false}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

    srv = HTTPServer(("127.0.0.1", 27189), MockBrokenBridge)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        cfg = AdvisorConfig(save_dir=tmp_path, live_bridge_url="http://127.0.0.1:27189")
        tm = TelemetryManager(cfg, GameDB())
        snap = tm.poll()
        assert snap is not None
        assert snap.mode == "settlement"
        assert snap.source == "save_fallback"
        cached_save = tm._read_save_snapshot()
        assert cached_save is not None
        assert cached_save.source == "save_file"
    finally:
        srv.shutdown()
        srv.server_close()

    snap_after = tm.poll()
    assert snap_after is not None
    assert snap_after.source == "save_file"


def test_healthy_bridge_in_menu_returns_live_menu_preview(tmp_path: pathlib.Path, monkeypatch) -> None:
    from http.server import BaseHTTPRequestHandler, HTTPServer

    mtime = _write_minimal_unfinished_save(tmp_path)
    monkeypatch.setattr("ats_advisor.telemetry.time.time", lambda: mtime + 60.0)

    class MockHealthyMenuBridge(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/api/health":
                body = json.dumps({"ok": True, "bridgeVersion": EXPECTED_BRIDGE_VERSION, "lastError": ""}).encode("utf-8")
            elif self.path == "/api/state":
                body = b'{"mode":"world_or_menu","timestamp":987654}'
            else:
                body = b'{"ready":false}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

    srv = HTTPServer(("127.0.0.1", 27190), MockHealthyMenuBridge)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        cfg = AdvisorConfig(save_dir=tmp_path, live_bridge_url="http://127.0.0.1:27190")
        tm = TelemetryManager(cfg, GameDB())
        snap = tm.poll()
        assert snap is not None
        assert snap.mode == "settlement"
        assert snap.source == "live_menu_preview"
    finally:
        srv.shutdown()
        srv.server_close()


def test_quiet_server_ignores_connection_aborted(monkeypatch) -> None:
    import io
    import sys
    from http.server import BaseHTTPRequestHandler

    buf = io.StringIO()
    monkeypatch.setattr(sys, "stderr", buf)
    srv = QuietThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    try:
        try:
            raise ConnectionAbortedError(10053, "software caused connection abort")
        except ConnectionAbortedError:
            srv.handle_error(None, ("100.119.27.26", 63019))
        assert buf.getvalue() == ""
    finally:
        srv.server_close()


def test_desktop_api_and_status_badge(tmp_path: pathlib.Path, monkeypatch) -> None:
    from ats_advisor.desktop_app import DesktopApi, format_status_badge

    cfg = AdvisorConfig(game_dir=tmp_path)
    hub = AdvisorStateHub(cfg)
    payload = hub.refresh_once()

    menu_payload = copy.deepcopy(payload)
    menu_payload["report"]["source"] = "live_menu_preview"
    menu_payload["bridge"]["bridgeOutdated"] = False
    txt, is_live, is_warn = format_status_badge(menu_payload)
    assert is_live is True
    assert is_warn is False
    assert "插件待重启更新" not in txt

    class FakeWin:
        def __init__(self) -> None:
            self.width = 1320
            self.height = 860
            self.on_top = False
            self.resized: list[tuple[int, int]] = []

        def resize(self, w: int, h: int) -> None:
            self.width, self.height = w, h
            self.resized.append((w, h))

        def create_file_dialog(self, *args, **kwargs):
            return [str(tmp_path / "good_game")]

    api = DesktopApi(hub=hub, local_url="http://127.0.0.1:8765", lan_urls=["192.168.1.10"])
    fake_win = FakeWin()
    api.attach_window(fake_win)

    info = api.get_desktop_info()
    assert info["is_desktop"] is True
    assert info["lan_urls"] == ["http://192.168.1.10:8765"]

    assert api.set_on_top(True)["on_top"] is True
    assert fake_win.on_top is True
    assert api.set_compact(True)["compact"] is True
    assert fake_win.resized[-1] == (440, 680)
    assert api.set_compact(False)["compact"] is False
    assert fake_win.resized[-1] == (1320, 860)

    assert api.open_external("javascript:alert(1)")["ok"] is False

    # Missing Against the Storm.exe fails cleanly
    res_bad = api.choose_game_dir()
    assert res_bad["ok"] is False

    # Valid game folder updates hub.config.game_dir
    good_dir = tmp_path / "good_game"
    good_dir.mkdir()
    (good_dir / "Against the Storm.exe").write_bytes(b"MZ")
    monkeypatch.setattr("ats_advisor.desktop_app.save_user_settings", lambda *a, **kw: None)
    res_ok = api.choose_game_dir()
    assert res_ok["ok"] is True
    assert hub.config.game_dir == good_dir
